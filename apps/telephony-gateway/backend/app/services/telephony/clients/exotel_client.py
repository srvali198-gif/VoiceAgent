"""Exotel Telecom Carrier REST API Client.

Handles secure communication with Exotel's cloud telephony platform.
All sensitive credentials (API Key, API Token) are handled as SecretStr
and never exposed in logs or exception representations.
"""

import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx

from backend.app.services.telephony.config import (
    TelephonySettings,
    get_telephony_settings,
)
from backend.app.services.telephony.errors import GatewayError, GatewayErrorCode
from backend.app.services.telephony.logging import (
    StructuredGatewayLogger,
    mask_identifier,
)

logger = logging.getLogger("telephony.exotel.client")
slog = StructuredGatewayLogger("telephony.exotel.client")


@dataclass(frozen=True)
class ExotelAuthStatus:
    """Safe authentication verification status without secret leakage."""

    is_authenticated: bool
    account_sid: str
    status_code: int
    message: str


class ExotelApiClient:
    """Async HTTP client for Exotel carrier operations."""

    def __init__(
        self,
        settings: TelephonySettings | None = None,
        http_client: httpx.AsyncClient | None = None,
        validate_on_init: bool = False,
    ) -> None:
        self.settings: TelephonySettings = settings or get_telephony_settings()
        self._http_client = http_client
        if validate_on_init:
            self.validate_configuration()

    def validate_configuration(self) -> None:
        """Validate that all required Exotel configuration settings are present.

        Raises:
            GatewayError: If any required setting (Account SID, API Key, API Token, Base URL, or ExoPhone) is missing.
        """
        if not self.settings.is_exotel_configured:
            missing = []
            if not self.account_sid:
                missing.append("EXOTEL_ACCOUNT_SID")
            if not self.settings.exotel_api_key.get_secret_value().strip():
                missing.append("EXOTEL_API_KEY")
            if not self.settings.exotel_api_token.get_secret_value().strip():
                missing.append("EXOTEL_API_TOKEN")
            if not self.exophone:
                missing.append("EXOTEL_EXOPHONE")
            if not self.base_url:
                missing.append("EXOTEL_BASE_URL")
            missing_str = ", ".join(missing) if missing else "incomplete settings"
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message=f"Exotel configuration is incomplete or missing required settings: {missing_str}",
            )

    def build_account_url(self, path: str = "") -> str:
        """Construct normalized account-specific Exotel API endpoint URL.

        Args:
            path: Relative path following /v1/Accounts/{account_sid}.
                  Example: '/Calls.json' or '/Numbers/{exophone}'.

        Returns:
            Normalized absolute URL.
        """
        clean_path = ("/" + path.lstrip("/")) if path else ""
        return f"{self.base_url}/v1/Accounts/{self.account_sid}{clean_path}"

    @property
    def account_sid(self) -> str:
        return self.settings.exotel_account_sid.strip()

    @property
    def exophone(self) -> str:
        return self.settings.exotel_exophone.strip()

    @property
    def base_url(self) -> str:
        return self.settings.exotel_base_url.rstrip("/")

    def _get_auth_tuple(self) -> tuple[str, str]:
        """Return HTTP Basic Auth credentials tuple safely."""
        return (
            self.settings.exotel_api_key.get_secret_value().strip(),
            self.settings.exotel_api_token.get_secret_value().strip(),
        )

    async def _get_client(self) -> httpx.AsyncClient:
        if self._http_client is not None:
            return self._http_client
        return httpx.AsyncClient(timeout=10.0)

    async def verify_authentication(self) -> ExotelAuthStatus:
        """Verify Exotel account credentials against Accounts endpoint."""
        if not self.settings.is_exotel_configured:
            return ExotelAuthStatus(
                is_authenticated=False,
                account_sid=self.account_sid or "unknown",
                status_code=400,
                message="Exotel configuration is incomplete or missing",
            )

        url = self.build_account_url()
        auth = self._get_auth_tuple()

        client = await self._get_client()
        should_close = self._http_client is None
        try:
            resp = await client.get(url, auth=auth)
            if resp.status_code == 200:
                logger.info("Exotel authentication verified successfully for account")
                return ExotelAuthStatus(
                    is_authenticated=True,
                    account_sid=self.account_sid,
                    status_code=200,
                    message="Exotel account credentials verified successfully",
                )
            if resp.status_code == 401:
                logger.warning("Exotel authentication failed: invalid credentials")
                return ExotelAuthStatus(
                    is_authenticated=False,
                    account_sid=self.account_sid,
                    status_code=401,
                    message="Exotel authentication failed: invalid API key or token",
                )
            return ExotelAuthStatus(
                is_authenticated=False,
                account_sid=self.account_sid,
                status_code=resp.status_code,
                message=f"Exotel returned unexpected status code: {resp.status_code}",
            )
        except (httpx.HTTPError, OSError) as err:
            logger.error("Error communicating with Exotel API: %s", type(err).__name__)
            return ExotelAuthStatus(
                is_authenticated=False,
                account_sid=self.account_sid,
                status_code=500,
                message=f"Exotel connection error: {type(err).__name__}",
            )
        finally:
            if should_close:
                await client.aclose()

    async def verify_exophone(self) -> bool:
        """Verify that the configured Exophone is associated with the account."""
        if not self.settings.is_exotel_configured or not self.exophone:
            return False

        url = self.build_account_url(f"/Numbers/{self.exophone}")
        auth = self._get_auth_tuple()

        client = await self._get_client()
        should_close = self._http_client is None
        try:
            resp = await client.get(url, auth=auth)
            return resp.status_code == 200
        except (httpx.HTTPError, OSError):
            return False
        finally:
            if should_close:
                await client.aclose()

    async def transfer_call(
        self,
        call_id: str,
        target_phone_number: str,
    ) -> dict[str, Any]:
        """Initiate human transfer via Exotel API."""
        if not self.settings.is_exotel_configured:
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message="Cannot initiate transfer: Exotel credentials not configured",
            )

        url = self.build_account_url(f"/Calls/{call_id}")
        auth = self._get_auth_tuple()
        headers = {"Accept": "application/json"}

        client = await self._get_client()
        should_close = self._http_client is None
        masked_target = mask_identifier(target_phone_number)
        masked_call_id = mask_identifier(call_id)
        slog.info(
            "exotel_transfer_call_requested",
            call_id=masked_call_id,
            target_phone=masked_target,
            account_sid=self.account_sid,
        )

        try:
            payload = {
                "PhoneNumber": target_phone_number,
                "CallerId": self.exophone,
            }
            resp = await client.post(url, data=payload, headers=headers, auth=auth)
            resp_body_snippet = resp.text[:500]
            slog.info(
                "exotel_transfer_call_response",
                call_id=masked_call_id,
                status_code=resp.status_code,
                response_body=resp_body_snippet,
            )

            if resp.status_code in (200, 201, 202):
                return {
                    "status": "transfer_initiated",
                    "call_id": call_id,
                    "target_phone_number": target_phone_number,
                    "provider": "exotel",
                }

            # Parse error details safely
            err_detail = resp_body_snippet
            try:
                err_json = resp.json()
                if "RestException" in err_json:
                    err_detail = str(err_json["RestException"].get("Message", resp_body_snippet))
            except (ValueError, KeyError, TypeError):
                logger.debug("Non-JSON or malformed error response from Exotel: %s", resp_body_snippet)

            slog.error(
                "exotel_transfer_call_failed",
                call_id=masked_call_id,
                status_code=resp.status_code,
                error_detail=err_detail,
            )

            raise GatewayError(
                code=GatewayErrorCode.CONNECTION_FAILED,
                message=f"Exotel call transfer failed with status {resp.status_code}: {err_detail}",
            )
        except httpx.TimeoutException as exc:
            slog.error("exotel_transfer_call_timeout", call_id=masked_call_id)
            raise GatewayError(
                code=GatewayErrorCode.TIMEOUT,
                message=f"Exotel call transfer request timed out: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            slog.error("exotel_transfer_call_http_error", call_id=masked_call_id, error=str(exc))
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message=f"Exotel call transfer communication error: {exc}",
            ) from exc
        finally:
            if should_close:
                await client.aclose()

    async def get_active_legs(self, call_sid: str) -> list[dict[str, Any]]:
        """Query active legs of an ongoing call via Exotel ActiveLegs API.

        Endpoint: GET /v1/Accounts/{AccountSid}/Calls/{CallSid}/ActiveLegs.json
        Official reference: https://docs.exotel.com/voice-apis/how-to-perform-listen-whisper-barge-using-lwb-api
        """
        cleaned_call_sid = (call_sid or "").strip()
        if not cleaned_call_sid:
            raise GatewayError(
                code=GatewayErrorCode.VALIDATION_FAILED,
                message="CallSid must be provided to query active legs",
            )

        if not self.settings.is_exotel_configured:
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message="Cannot query active legs: Exotel credentials not configured",
            )

        url = self.build_account_url(f"/Calls/{cleaned_call_sid}/ActiveLegs.json")
        auth = self._get_auth_tuple()
        headers = {"Accept": "application/json"}

        client = await self._get_client()
        should_close = self._http_client is None
        masked_call_sid = mask_identifier(cleaned_call_sid)
        slog.info(
            "exotel_get_active_legs_requested",
            call_id=masked_call_sid,
            account_sid=self.account_sid,
        )

        try:
            resp = await client.get(url, headers=headers, auth=auth)
            resp_body_snippet = resp.text[:500]
            slog.info(
                "exotel_get_active_legs_response",
                call_id=masked_call_sid,
                status_code=resp.status_code,
                response_body=resp_body_snippet,
            )

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except (ValueError, TypeError) as json_err:
                    slog.error(
                        "exotel_get_active_legs_malformed_json",
                        call_id=masked_call_sid,
                        error=str(json_err),
                    )
                    raise GatewayError(
                        code=GatewayErrorCode.INVALID_FRAME_TYPE,
                        message=f"Malformed JSON in Exotel ActiveLegs response: {json_err}",
                    ) from json_err

                raw_legs = data.get("Legs") or data.get("legs") or []
                if isinstance(raw_legs, dict):
                    return [raw_legs]
                if isinstance(raw_legs, list):
                    return [leg for leg in raw_legs if isinstance(leg, dict)]
                return []

            if resp.status_code == 404:
                # Call is not in progress or no active legs exist
                slog.info(
                    "exotel_get_active_legs_call_not_found_or_ended",
                    call_id=masked_call_sid,
                    status_code=resp.status_code,
                )
                return []

            if resp.status_code in (401, 403):
                slog.error(
                    "exotel_get_active_legs_auth_failed",
                    call_id=masked_call_sid,
                    status_code=resp.status_code,
                )
                raise GatewayError(
                    code=GatewayErrorCode.AUTHENTICATION_FAILED,
                    message=f"Exotel ActiveLegs authentication failed with status {resp.status_code}",
                )

            if resp.status_code == 429:
                slog.error("exotel_get_active_legs_rate_limited", call_id=masked_call_sid)
                raise GatewayError(
                    code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                    message="Exotel rate limit exceeded while querying active legs",
                )

            err_detail = resp_body_snippet
            try:
                err_json = resp.json()
                if "RestException" in err_json:
                    err_detail = str(err_json["RestException"].get("Message", resp_body_snippet))
            except (ValueError, KeyError, TypeError):
                pass

            slog.error(
                "exotel_get_active_legs_failed",
                call_id=masked_call_sid,
                status_code=resp.status_code,
                error_detail=err_detail,
            )
            raise GatewayError(
                code=GatewayErrorCode.CONNECTION_FAILED,
                message=f"Exotel ActiveLegs query failed with status {resp.status_code}: {err_detail}",
            )

        except httpx.TimeoutException as exc:
            slog.error("exotel_get_active_legs_timeout", call_id=masked_call_sid)
            raise GatewayError(
                code=GatewayErrorCode.TIMEOUT,
                message=f"Exotel ActiveLegs request timed out: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            slog.error("exotel_get_active_legs_http_error", call_id=masked_call_sid, error=str(exc))
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message=f"Exotel ActiveLegs communication error: {exc}",
            ) from exc
        finally:
            if should_close:
                await client.aclose()

    async def hangup_leg(self, call_sid: str, leg_sid: str) -> dict[str, Any]:
        """Hang up a specific active call leg via Exotel Call Disconnect API.

        Endpoint: PUT /v1/Accounts/{AccountSid}/Calls/{CallSid}/Legs/{LegSid}
        Payload: Action=hangup (application/x-www-form-urlencoded)
        Official reference: https://docs.exotel.com/voice-apis/how-to-perform-listen-whisper-barge-using-lwb-api
        """
        cleaned_call_sid = (call_sid or "").strip()
        cleaned_leg_sid = (leg_sid or "").strip()
        if not cleaned_call_sid:
            raise GatewayError(
                code=GatewayErrorCode.VALIDATION_FAILED,
                message="CallSid must be provided to hang up a call leg",
            )
        if not cleaned_leg_sid:
            raise GatewayError(
                code=GatewayErrorCode.VALIDATION_FAILED,
                message="LegSid must be provided to hang up a call leg",
            )

        if not self.settings.is_exotel_configured:
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message="Cannot hang up leg: Exotel credentials not configured",
            )

        url = self.build_account_url(f"/Calls/{cleaned_call_sid}/Legs/{cleaned_leg_sid}")
        auth = self._get_auth_tuple()
        headers = {"Accept": "application/json"}
        payload = {"Action": "hangup"}

        client = await self._get_client()
        should_close = self._http_client is None
        masked_call_sid = mask_identifier(cleaned_call_sid)
        masked_leg_sid = mask_identifier(cleaned_leg_sid)
        slog.info(
            "exotel_hangup_leg_requested",
            call_id=masked_call_sid,
            leg_id=masked_leg_sid,
            account_sid=self.account_sid,
        )

        try:
            resp = await client.put(url, data=payload, headers=headers, auth=auth)
            resp_body_snippet = resp.text[:500]
            slog.info(
                "exotel_hangup_leg_response",
                call_id=masked_call_sid,
                leg_id=masked_leg_sid,
                status_code=resp.status_code,
                response_body=resp_body_snippet,
            )

            if resp.status_code in (200, 201, 202):
                parsed_last_action = "hangup"
                try:
                    data = resp.json()
                    leg_data = data.get("legs") or data.get("Legs") or data.get("Leg") or {}
                    if isinstance(leg_data, dict):
                        parsed_last_action = leg_data.get("LastAction") or "hangup"
                except (ValueError, TypeError):
                    pass

                return {
                    "status": "hangup_accepted",
                    "call_sid": cleaned_call_sid,
                    "leg_sid": cleaned_leg_sid,
                    "last_action": parsed_last_action,
                    "status_code": resp.status_code,
                    "provider": "exotel",
                }

            if resp.status_code == 404:
                # Leg not found or already hung up / disconnected
                slog.info(
                    "exotel_hangup_leg_already_terminated_or_not_found",
                    call_id=masked_call_sid,
                    leg_id=masked_leg_sid,
                    status_code=resp.status_code,
                )
                return {
                    "status": "already_terminated",
                    "call_sid": cleaned_call_sid,
                    "leg_sid": cleaned_leg_sid,
                    "status_code": 404,
                    "provider": "exotel",
                }

            if resp.status_code in (401, 403):
                slog.error(
                    "exotel_hangup_leg_auth_failed",
                    call_id=masked_call_sid,
                    leg_id=masked_leg_sid,
                    status_code=resp.status_code,
                )
                raise GatewayError(
                    code=GatewayErrorCode.AUTHENTICATION_FAILED,
                    message=f"Exotel hangup authentication failed with status {resp.status_code}",
                )

            if resp.status_code == 429:
                slog.error(
                    "exotel_hangup_leg_rate_limited",
                    call_id=masked_call_sid,
                    leg_id=masked_leg_sid,
                )
                raise GatewayError(
                    code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                    message="Exotel rate limit exceeded while requesting leg hangup",
                )

            err_detail = resp_body_snippet
            try:
                err_json = resp.json()
                if "RestException" in err_json:
                    err_detail = str(err_json["RestException"].get("Message", resp_body_snippet))
            except (ValueError, KeyError, TypeError):
                pass

            slog.error(
                "exotel_hangup_leg_failed",
                call_id=masked_call_sid,
                leg_id=masked_leg_sid,
                status_code=resp.status_code,
                error_detail=err_detail,
            )
            raise GatewayError(
                code=GatewayErrorCode.CONNECTION_FAILED,
                message=f"Exotel leg hangup failed with status {resp.status_code}: {err_detail}",
            )

        except httpx.TimeoutException as exc:
            slog.error(
                "exotel_hangup_leg_timeout",
                call_id=masked_call_sid,
                leg_id=masked_leg_sid,
            )
            raise GatewayError(
                code=GatewayErrorCode.TIMEOUT,
                message=f"Exotel leg hangup request timed out: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            slog.error(
                "exotel_hangup_leg_http_error",
                call_id=masked_call_sid,
                leg_id=masked_leg_sid,
                error=str(exc),
            )
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message=f"Exotel leg hangup communication error: {exc}",
            ) from exc
        finally:
            if should_close:
                await client.aclose()

    def select_active_leg(
        self,
        legs: list[dict[str, Any]],
        caller_number: str | None = None,
        call_direction: str | None = None,
    ) -> dict[str, Any]:
        """Select the target active leg to hang up based on approved deterministic policy.

        Policy rules (strictly avoids blind legs[0] selection):
        1. Exclude legs with Status != 'in-progress' or LastAction == 'hangup'.
        2. If caller_number or target phone is supplied, match normalized digits
           against PhoneNumber or EndUserNumber.
        3. If call_direction is supplied, match against Origin ('inbound', 'outbound', etc.).
        4. If exactly 1 active leg exists and no conflicting criteria, select it.
        5. If multiple active legs exist and cannot be unambiguously distinguished,
           raise GatewayError(VALIDATION_FAILED) rather than guessing.
        """
        if not legs:
            raise GatewayError(
                code=GatewayErrorCode.VALIDATION_FAILED,
                message="Cannot select leg from empty active legs list",
            )

        # 1. Filter out completed/terminated legs
        in_progress_legs = [
            l for l in legs
            if str(l.get("Status", "")).lower() == "in-progress"
            and str(l.get("LastAction", "")).lower() != "hangup"
        ]

        if not in_progress_legs:
            raise GatewayError(
                code=GatewayErrorCode.VALIDATION_FAILED,
                message="No in-progress active legs eligible for termination",
            )

        # Helper to normalize digits for phone number comparison
        def _clean_num(n: str | None) -> str:
            if not n:
                return ""
            digits = re.sub(r"\D", "", n)
            return digits[-10:] if len(digits) >= 10 else digits

        clean_caller = _clean_num(caller_number)

        # 2. Try phone number matching if caller_number provided
        if clean_caller:
            matching_phone_legs = [
                l for l in in_progress_legs
                if _clean_num(str(l.get("PhoneNumber") or l.get("EndUserNumber") or "")) == clean_caller
            ]
            if len(matching_phone_legs) == 1:
                return matching_phone_legs[0]
            if len(matching_phone_legs) > 1:
                in_progress_legs = matching_phone_legs

        # 3. Try call_direction origin matching
        direction = (call_direction or "").lower()
        if direction in ("inbound", "outbound"):
            matching_origin_legs = [
                l for l in in_progress_legs
                if direction in str(l.get("Origin", "")).lower()
            ]
            if len(matching_origin_legs) == 1:
                return matching_origin_legs[0]
            if len(matching_origin_legs) > 1:
                in_progress_legs = matching_origin_legs

        # 4. If exactly one candidate remains, select it safely
        if len(in_progress_legs) == 1:
            return in_progress_legs[0]

        # 5. Ambiguous multi-leg scenario: refuse to guess without evidence
        raise GatewayError(
            code=GatewayErrorCode.VALIDATION_FAILED,
            message=(
                f"Ambiguous active legs: found {len(in_progress_legs)} active legs but could not "
                "unambiguously select caller leg without evidence. Guessing legs[0] is prohibited."
            ),
        )

    async def terminate_call(
        self,
        call_sid: str,
        caller_number: str | None = None,
        call_direction: str | None = None,
    ) -> dict[str, Any]:
        """Perform end-to-end carrier-side call termination via ActiveLegs and Call Disconnect APIs.

        Discovers active legs, applies deterministic leg-selection policy, and issues PUT hangup.
        """
        cleaned_call_sid = (call_sid or "").strip()
        if not cleaned_call_sid:
            raise GatewayError(
                code=GatewayErrorCode.VALIDATION_FAILED,
                message="CallSid must be provided to terminate call",
            )

        active_legs = await self.get_active_legs(cleaned_call_sid)
        if not active_legs:
            slog.info(
                "exotel_terminate_call_no_active_legs",
                call_id=mask_identifier(cleaned_call_sid),
            )
            return {
                "status": "no_active_legs",
                "call_sid": cleaned_call_sid,
                "provider": "exotel",
                "message": "Call has no active legs; already ended or invalid",
            }

        try:
            target_leg = self.select_active_leg(
                legs=active_legs,
                caller_number=caller_number,
                call_direction=call_direction,
            )
        except GatewayError as sel_err:
            slog.error(
                "exotel_terminate_call_selection_failed",
                call_id=mask_identifier(cleaned_call_sid),
                error=sel_err.message,
            )
            raise

        leg_sid = str(target_leg.get("Sid") or target_leg.get("LegSid") or "").strip()
        if not leg_sid:
            raise GatewayError(
                code=GatewayErrorCode.VALIDATION_FAILED,
                message=f"Selected leg record is missing Sid: {target_leg}",
            )
        return await self.hangup_leg(call_sid=cleaned_call_sid, leg_sid=leg_sid)

    async def get_call_details(self, call_sid: str) -> dict[str, Any]:
        """Fetch call details and recording status via single-call Call Details API.

        Endpoint: GET /v1/Accounts/{AccountSid}/Calls/{CallSid}.json
        Official reference: https://developer.exotel.com/docs/voice-v1/api-reference/call-details
        """
        cleaned_call_sid = (call_sid or "").strip()
        if not cleaned_call_sid:
            raise GatewayError(
                code=GatewayErrorCode.VALIDATION_FAILED,
                message="CallSid must be provided to retrieve call details",
            )

        if not self.settings.is_exotel_configured:
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message="Cannot retrieve call details: Exotel credentials not configured",
            )

        url = self.build_account_url(f"/Calls/{cleaned_call_sid}.json")
        auth = self._get_auth_tuple()
        headers = {"Accept": "application/json"}

        client = await self._get_client()
        should_close = self._http_client is None
        masked_call_sid = mask_identifier(cleaned_call_sid)
        slog.info(
            "exotel_get_call_details_requested",
            call_id=masked_call_sid,
            account_sid=self.account_sid,
        )

        try:
            resp = await client.get(url, headers=headers, auth=auth)
            resp_body_snippet = resp.text[:500]

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except (ValueError, TypeError) as json_err:
                    slog.error(
                        "exotel_get_call_details_malformed_json",
                        call_id=masked_call_sid,
                        error=str(json_err),
                    )
                    raise GatewayError(
                        code=GatewayErrorCode.INVALID_FRAME_TYPE,
                        message=f"Malformed JSON in Exotel Call Details response: {json_err}",
                    ) from json_err

                call_data = data.get("Call") or data.get("call") or data
                has_rec = bool(call_data.get("RecordingUrl") or call_data.get("recording_url"))
                slog.info(
                    "exotel_get_call_details_success",
                    call_id=masked_call_sid,
                    status=call_data.get("Status") or call_data.get("status"),
                    duration=call_data.get("Duration") or call_data.get("duration"),
                    has_recording=has_rec,
                )
                return call_data

            if resp.status_code == 404:
                slog.info(
                    "exotel_get_call_details_not_found",
                    call_id=masked_call_sid,
                    status_code=404,
                )
                return {}

            if resp.status_code in (401, 403):
                slog.error(
                    "exotel_get_call_details_auth_failed",
                    call_id=masked_call_sid,
                    status_code=resp.status_code,
                )
                raise GatewayError(
                    code=GatewayErrorCode.AUTHENTICATION_FAILED,
                    message=f"Exotel Call Details authentication failed with status {resp.status_code}",
                )

            if resp.status_code == 429:
                slog.error("exotel_get_call_details_rate_limited", call_id=masked_call_sid)
                raise GatewayError(
                    code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                    message="Exotel rate limit exceeded while querying call details",
                )

            err_detail = resp_body_snippet
            try:
                err_json = resp.json()
                if "RestException" in err_json:
                    err_detail = str(err_json["RestException"].get("Message", resp_body_snippet))
            except (ValueError, KeyError, TypeError):
                pass

            slog.error(
                "exotel_get_call_details_failed",
                call_id=masked_call_sid,
                status_code=resp.status_code,
                error_detail=err_detail,
            )
            raise GatewayError(
                code=GatewayErrorCode.CONNECTION_FAILED,
                message=f"Exotel Call Details query failed with status {resp.status_code}: {err_detail}",
            )

        except httpx.TimeoutException as exc:
            slog.error("exotel_get_call_details_timeout", call_id=masked_call_sid)
            raise GatewayError(
                code=GatewayErrorCode.TIMEOUT,
                message=f"Exotel Call Details request timed out: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            slog.error("exotel_get_call_details_http_error", call_id=masked_call_sid, error=str(exc))
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message=f"Exotel Call Details communication error: {exc}",
            ) from exc
        finally:
            if should_close:
                await client.aclose()

    async def sync_calls_bulk(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        from_number: str | None = None,
        to_number: str | None = None,
        page_size: int = 50,
        max_pages: int = 5,
    ) -> dict[str, Any]:
        """Synchronize historical call logs using Exotel's Bulk Call Details API.

        Endpoint: GET /v1/Accounts/{AccountSid}/Calls.json
        Official reference: https://developer.exotel.com/api/call-details-bulk
        """
        if not self.settings.is_exotel_configured:
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message="Cannot synchronize call logs: Exotel credentials not configured",
            )

        auth = self._get_auth_tuple()
        headers = {"Accept": "application/json"}
        client = await self._get_client()
        should_close = self._http_client is None

        all_calls: list[dict[str, Any]] = []
        next_url: str | None = self.build_account_url("/Calls.json")
        params: dict[str, Any] = {"PageSize": page_size}

        if start_date:
            params["Date"] = f">={start_date}"
        if from_number:
            params["From"] = from_number
        if to_number:
            params["To"] = to_number

        pages_count = 0
        has_more = False

        try:
            while next_url and pages_count < max_pages:
                pages_count += 1
                slog.info(
                    "exotel_sync_calls_bulk_page_requested",
                    page=pages_count,
                    account_sid=self.account_sid,
                )

                resp = await client.get(
                    next_url,
                    params=params if pages_count == 1 else None,
                    headers=headers,
                    auth=auth,
                )

                if resp.status_code == 200:
                    try:
                        data = resp.json()
                    except (ValueError, TypeError) as json_err:
                        slog.error("exotel_sync_calls_bulk_malformed_json", error=str(json_err))
                        raise GatewayError(
                            code=GatewayErrorCode.INVALID_FRAME_TYPE,
                            message=f"Malformed JSON in Exotel Bulk Call response: {json_err}",
                        ) from json_err

                    # Exotel bulk format: {"Calls": [{"Sid": "..."}, ...]} or list directly
                    raw_calls = (
                        data.get("Calls")
                        or data.get("calls")
                        or data.get("Call")
                        or []
                    )
                    if isinstance(raw_calls, dict):
                        raw_calls = [raw_calls]

                    for c in raw_calls:
                        if isinstance(c, dict):
                            all_calls.append(c)

                    # Extract next page URI
                    next_page_uri = (
                        data.get("NextPageUri")
                        or data.get("next_page_uri")
                        or (data.get("meta", {}).get("next_page_url") if isinstance(data.get("meta"), dict) else None)
                    )

                    if next_page_uri:
                        if next_page_uri.startswith("http"):
                            next_url = next_page_uri
                        else:
                            next_url = f"{self.base_url.rstrip('/')}/{next_page_uri.lstrip('/')}"
                        has_more = True
                    else:
                        next_url = None
                        has_more = False

                elif resp.status_code in (401, 403):
                    raise GatewayError(
                        code=GatewayErrorCode.AUTHENTICATION_FAILED,
                        message=f"Exotel Bulk API authentication failed with status {resp.status_code}",
                    )
                elif resp.status_code == 429:
                    raise GatewayError(
                        code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                        message="Exotel Bulk API rate limit exceeded during synchronization",
                    )
                else:
                    raise GatewayError(
                        code=GatewayErrorCode.CONNECTION_FAILED,
                        message=f"Exotel Bulk API query failed with status {resp.status_code}",
                    )

            return {
                "calls": all_calls,
                "total_fetched": len(all_calls),
                "pages_fetched": pages_count,
                "has_more": has_more,
            }

        except httpx.TimeoutException as exc:
            raise GatewayError(
                code=GatewayErrorCode.TIMEOUT,
                message=f"Exotel Bulk API synchronization timed out: {exc}",
            ) from exc
        except httpx.HTTPError as exc:
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message=f"Exotel Bulk API communication error: {exc}",
            ) from exc
        finally:
            if should_close:
                await client.aclose()

    async def fetch_recording_stream(
        self,
        recording_url: str,
    ) -> httpx.Response:
        """Stream recording audio safely without exposing credentials.

        Follows HTTP redirects and injects Exotel Basic Auth if targeting Exotel API.
        """
        cleaned_url = (recording_url or "").strip()
        if not cleaned_url or not cleaned_url.startswith(("http://", "https://")):
            raise GatewayError(
                code=GatewayErrorCode.VALIDATION_FAILED,
                message="Invalid recording URL for streaming",
            )

        client = await self._get_client()
        auth = self._get_auth_tuple() if "exotel.com" in cleaned_url else None

        try:
            resp = await client.get(cleaned_url, auth=auth, follow_redirects=True)
            return resp
        except (httpx.HTTPError, OSError) as exc:
            raise GatewayError(
                code=GatewayErrorCode.SERVICE_UNAVAILABLE,
                message=f"Failed to fetch recording stream from provider: {exc}",
            ) from exc


