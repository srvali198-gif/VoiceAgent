"""Outbound calling compliance gate (TRAI TCCCPR / DLT / NCPR / DPDP). Fails closed.

EVERY outbound dial must pass ALL gates below. They are checked in code, right before
the call is placed (callback_scheduler.execute_callback) and before a campaign recipient
is dispatched (campaigns.dispatch_campaign / campaign_eligibility). No single setting can
unlock outbound calling:

  1. RELEASE_LOCK        the V1 release (settings.VERSION 1.x) never calls out.
  2. KILL_SWITCH         the outbound feature flag must be on AND the kill switch off.
  3. LEGAL_SIGNOFF       LEGAL_SIGNOFF below must name the reviewer and date. It is a code
                         constant, so turning it on needs a reviewed commit, not an env var.
  4. DLT_DECLARED        an approved, unexpired dlt_declarations row for this organisation,
                         caller id, template and purpose.
  5. NUMBERING_SERIES    promotional calls only from a 140-series number; service and
                         transactional calls only from a 160-series number; never from a
                         plain 10-digit mobile or landline.
  6. CONSENT_REGISTRY    a valid (given, not revoked, not expired) contact_consents row for
                         this number and purpose.
  7. DND_SCRUB           an NCPR scrub of this number, not older than DND_SCRUB_MAX_AGE,
                         that says "not_registered".
  8. CALLING_HOURS       inside 09:00-21:00 India time (narrowed further by the campaign or
                         organisation window, never widened).
  9. SUPPRESSION         the number is not on the do-not-contact list (suppression_records,
                         callback_suppressions) and has no open opt-out.
 10. AI_DISCLOSURE       the voice engine that will take the call states the AI disclosure
                         at the start (VOICE_ENGINE_COMPLIANCE_NOTICE_VERSION is set to the
                         notice version it runs).

LAWYER: the 140/160 split, the scrub age, whether explicit consent lets a DND-registered
number be called for service calls, and the calling hours need confirmation.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from typing import List, Optional, Tuple
from zoneinfo import ZoneInfo

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("outbound_compliance")

IST = ZoneInfo("Asia/Kolkata")
EARLIEST = time(9, 0)
LATEST = time(21, 0)
DND_SCRUB_MAX_AGE = timedelta(hours=24)

PURPOSES = ("promotional", "service", "transactional")


@dataclass(frozen=True)
class LegalSignoff:
    reviewer: str
    date: str          # YYYY-MM-DD
    reference: str     # where the written opinion is kept


# Set ONLY after the lawyer has signed off outbound calling, in a reviewed commit.
LEGAL_SIGNOFF: Optional[LegalSignoff] = None

GATE_ORDER = (
    "RELEASE_LOCK", "KILL_SWITCH", "LEGAL_SIGNOFF", "DLT_DECLARED", "NUMBERING_SERIES",
    "CONSENT_REGISTRY", "DND_SCRUB", "CALLING_HOURS", "SUPPRESSION", "AI_DISCLOSURE",
)


@dataclass
class OutboundGateContext:
    """Everything the gates look at. Built by load_context(); plain data so tests need no DB."""
    organization_id: str
    destination: str                       # normalised +91...
    caller_id: str
    purpose: str
    dlt_template_id: Optional[str]
    now: datetime
    release_version: str
    outbound_allowed_by_flags: bool
    legal_signoff: Optional[LegalSignoff]
    dlt_approved: bool
    consent_valid: bool
    scrub_result: Optional[str]            # latest scrub result, None = never scrubbed
    scrub_checked_at: Optional[datetime]
    suppressed: bool
    disclosure_notice_version: Optional[str]
    window_start: time = EARLIEST
    window_end: time = LATEST
    load_errors: List[str] = field(default_factory=list)


@dataclass
class OutboundGateResult:
    allowed: bool
    failures: List[str]

    @property
    def reason(self) -> str:
        return "ELIGIBLE" if self.allowed else "OUTBOUND_COMPLIANCE_" + self.failures[0]


def normalize_destination(phone: str) -> str:
    d = re.sub(r"\D", "", phone or "")
    if len(d) == 10:
        return "+91" + d
    if len(d) == 11 and d.startswith("0"):
        return "+91" + d[1:]
    if len(d) == 12 and d.startswith("91"):
        return "+" + d
    return ("+" + d) if d else ""


def _national_digits(caller_id: str) -> str:
    d = re.sub(r"\D", "", caller_id or "")
    if d.startswith("91") and len(d) > 10:
        d = d[2:]
    if d.startswith("0"):
        d = d[1:]
    return d


def numbering_series_ok(caller_id: str, purpose: str) -> bool:
    """140-series for promotional, 160-series for service/transactional; never a 10-digit number."""
    d = _national_digits(caller_id)
    if purpose == "promotional":
        return d.startswith("140") and len(d) == 10
    if purpose in ("service", "transactional"):
        return d.startswith("160") and len(d) == 10
    return False


def evaluate(ctx: OutboundGateContext) -> OutboundGateResult:
    """Run every gate; return all failures (in GATE_ORDER), not just the first."""
    failed: List[str] = []

    if str(ctx.release_version).startswith("1."):
        failed.append("RELEASE_LOCK")
    if not ctx.outbound_allowed_by_flags:
        failed.append("KILL_SWITCH")
    s = ctx.legal_signoff
    if not (s and s.reviewer.strip() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", s.date or "") and s.reference.strip()):
        failed.append("LEGAL_SIGNOFF")
    if ctx.purpose not in PURPOSES or not ctx.dlt_template_id or not ctx.dlt_approved:
        failed.append("DLT_DECLARED")
    if not numbering_series_ok(ctx.caller_id, ctx.purpose):
        failed.append("NUMBERING_SERIES")
    if not ctx.consent_valid:
        failed.append("CONSENT_REGISTRY")
    scrub_fresh = bool(ctx.scrub_checked_at) and (ctx.now - ctx.scrub_checked_at) <= DND_SCRUB_MAX_AGE
    if ctx.scrub_result != "not_registered" or not scrub_fresh:
        failed.append("DND_SCRUB")
    local = ctx.now.astimezone(IST).time()
    start = max(ctx.window_start, EARLIEST)
    end = min(ctx.window_end, LATEST)
    if not (start <= local < end):
        failed.append("CALLING_HOURS")
    if ctx.suppressed or not ctx.destination:
        failed.append("SUPPRESSION")
    if not ctx.disclosure_notice_version:
        failed.append("AI_DISCLOSURE")
    if ctx.load_errors:
        # Could not read some evidence: fail closed on everything that depends on the DB.
        for gate in ("DLT_DECLARED", "CONSENT_REGISTRY", "DND_SCRUB", "SUPPRESSION"):
            if gate not in failed:
                failed.append(gate)

    failed.sort(key=GATE_ORDER.index)
    return OutboundGateResult(allowed=not failed, failures=failed)


def _parse_window(value: Optional[str], default: time) -> time:
    try:
        return time.fromisoformat(value) if value else default
    except ValueError:
        return default


async def load_context(
    db,
    organization_id,
    destination: str,
    caller_id: str,
    purpose: str,
    dlt_template_id: Optional[str],
    window_start: Optional[str] = None,
    window_end: Optional[str] = None,
    now: Optional[datetime] = None,
) -> OutboundGateContext:
    from sqlalchemy import text

    now = now or datetime.now(timezone.utc)
    dest = normalize_destination(destination)
    org = str(organization_id)
    errors: List[str] = []

    async def scalar(sql: str, **params):
        try:
            return (await db.execute(text(sql), params)).first()
        except Exception as e:  # missing table / DB error -> fail closed
            errors.append(type(e).__name__)
            return None

    dlt = await scalar(
        """SELECT 1 FROM public.dlt_declarations
            WHERE organization_id = CAST(:org AS uuid) AND template_id = :tpl AND purpose = :purpose
              AND regexp_replace(caller_id, '\\D', '', 'g') = regexp_replace(:caller, '\\D', '', 'g')
              AND status = 'approved' AND (valid_until IS NULL OR valid_until > :now) LIMIT 1""",
        org=org, tpl=dlt_template_id or "", purpose=purpose, caller=caller_id or "", now=now,
    ) if dlt_template_id else None
    consent = await scalar(
        """SELECT 1 FROM public.contact_consents
            WHERE organization_id = CAST(:org AS uuid) AND phone_e164 = :dest AND purpose = :purpose
              AND given_at <= :now AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at > :now) LIMIT 1""",
        org=org, dest=dest, purpose=purpose, now=now,
    )
    scrub = await scalar(
        """SELECT result, checked_at FROM public.dnd_scrub_results
            WHERE organization_id = CAST(:org AS uuid) AND phone_e164 = :dest
            ORDER BY checked_at DESC LIMIT 1""",
        org=org, dest=dest,
    )
    suppressed = await scalar(
        """SELECT 1 WHERE EXISTS (SELECT 1 FROM public.suppression_records
                                  WHERE organization_id = CAST(:org AS uuid) AND phone_number = :dest)
                     OR EXISTS (SELECT 1 FROM public.callback_suppressions
                                  WHERE organization_id = CAST(:org AS uuid) AND phone_number = :dest)""",
        org=org, dest=dest,
    )

    return OutboundGateContext(
        organization_id=org,
        destination=dest,
        caller_id=caller_id or "",
        purpose=purpose,
        dlt_template_id=dlt_template_id,
        now=now,
        release_version=settings.VERSION,
        outbound_allowed_by_flags=bool(settings.is_outbound_calls_allowed),
        legal_signoff=LEGAL_SIGNOFF,
        dlt_approved=dlt is not None,
        consent_valid=consent is not None,
        scrub_result=scrub[0] if scrub else None,
        scrub_checked_at=scrub[1] if scrub else None,
        suppressed=suppressed is not None,
        disclosure_notice_version=(getattr(settings, "VOICE_ENGINE_COMPLIANCE_NOTICE_VERSION", "") or "").strip() or None,
        window_start=_parse_window(window_start, EARLIEST),
        window_end=_parse_window(window_end, LATEST),
        load_errors=errors,
    )


async def record_block(db, ctx: OutboundGateContext, result: OutboundGateResult, path: str) -> None:
    """Write an outbound_gate_blocked audit event (number as hash + last 4 only). Never raises."""
    from sqlalchemy import text

    try:
        phone_hash = hashlib.sha256(ctx.destination.encode()).hexdigest() if ctx.destination else None
        await db.execute(
            text("""INSERT INTO public.compliance_events
                        (organization_id, event_type, source, phone_hash, phone_last4, details)
                    VALUES (CAST(:org AS uuid), 'outbound_gate_blocked', 'backend', :hash, :last4, CAST(:details AS jsonb))"""),
            {
                "org": ctx.organization_id, "hash": phone_hash, "last4": ctx.destination[-4:] or None,
                "details": json.dumps({"failed_gates": result.failures, "path": path, "purpose": ctx.purpose}),
            },
        )
    except Exception as e:
        logger.warning(f"[OUTBOUND_GATE] could not write audit event: {type(e).__name__}")


async def enforce(
    db,
    organization_id,
    destination: str,
    caller_id: str,
    purpose: str,
    dlt_template_id: Optional[str],
    path: str,
    window_start: Optional[str] = None,
    window_end: Optional[str] = None,
) -> OutboundGateResult:
    """Load evidence, evaluate every gate, audit a block. Returns the result; the caller must not dial unless allowed."""
    ctx = await load_context(db, organization_id, destination, caller_id, purpose, dlt_template_id,
                             window_start, window_end)
    result = evaluate(ctx)
    if not result.allowed:
        logger.info(f"[OUTBOUND_GATE] blocked path={path} failed={','.join(result.failures)}")
        await record_block(db, ctx, result, path)
    return result

