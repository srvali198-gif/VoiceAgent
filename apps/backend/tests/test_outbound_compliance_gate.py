"""Outbound compliance gate + migration 00018 static checks (no database needed)."""
import re
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import pytest

from app.services import outbound_compliance as oc

ROOT = Path(__file__).resolve().parent.parent
MIGRATION = ROOT / "migrations" / "00018_privacy_and_telecom_compliance.sql"
FULL = ROOT / "migrations" / "supabase_init_full_schema.sql"
BLOCK_START = "-- >>> privacy-and-telecom-compliance"
BLOCK_END = "-- <<< privacy-and-telecom-compliance"

# 11:00 IST on a weekday
NOW = datetime(2026, 12, 7, 5, 30, tzinfo=timezone.utc)
SIGNOFF = oc.LegalSignoff(reviewer="Counsel", date="2027-01-15", reference="opinion-001")


def _all_pass(**over) -> oc.OutboundGateContext:
    ctx = oc.OutboundGateContext(
        organization_id="61e683cf-9584-408c-a73f-019c50b967de",
        destination="+919876543210",
        caller_id="1401234567",
        purpose="promotional",
        dlt_template_id="1107000000000001",
        now=NOW,
        release_version="2.0.0",
        outbound_allowed_by_flags=True,
        legal_signoff=SIGNOFF,
        dlt_approved=True,
        consent_valid=True,
        scrub_result="not_registered",
        scrub_checked_at=NOW - timedelta(hours=2),
        suppressed=False,
        disclosure_notice_version="2026-12-04.1",
    )
    return replace(ctx, **over)


def test_everything_in_place_passes():
    assert oc.evaluate(_all_pass()).allowed


def test_today_everything_is_blocked():
    """Defaults as shipped: V1, flags off, no sign-off, no evidence."""
    ctx = _all_pass(release_version="1.0.0", outbound_allowed_by_flags=False, legal_signoff=oc.LEGAL_SIGNOFF,
                    dlt_approved=False, consent_valid=False, scrub_result=None, scrub_checked_at=None,
                    disclosure_notice_version=None)
    res = oc.evaluate(ctx)
    assert not res.allowed
    assert res.failures == ["RELEASE_LOCK", "KILL_SWITCH", "LEGAL_SIGNOFF", "DLT_DECLARED",
                            "CONSENT_REGISTRY", "DND_SCRUB", "AI_DISCLOSURE"]
    assert res.reason == "OUTBOUND_COMPLIANCE_RELEASE_LOCK"


def test_legal_signoff_is_a_code_constant_and_unset():
    assert oc.LEGAL_SIGNOFF is None


@pytest.mark.parametrize("over,gate", [
    ({"release_version": "1.4.0"}, "RELEASE_LOCK"),
    ({"outbound_allowed_by_flags": False}, "KILL_SWITCH"),
    ({"legal_signoff": None}, "LEGAL_SIGNOFF"),
    ({"legal_signoff": oc.LegalSignoff("", "2027-01-01", "x")}, "LEGAL_SIGNOFF"),
    ({"dlt_approved": False}, "DLT_DECLARED"),
    ({"dlt_template_id": None}, "DLT_DECLARED"),
    ({"purpose": "marketing"}, "DLT_DECLARED"),
    ({"caller_id": "04045900094"}, "NUMBERING_SERIES"),
    ({"caller_id": "9876543210"}, "NUMBERING_SERIES"),
    ({"caller_id": "1601234567"}, "NUMBERING_SERIES"),  # 160 is not for promotional
    ({"consent_valid": False}, "CONSENT_REGISTRY"),
    ({"scrub_result": "fully_blocked"}, "DND_SCRUB"),
    ({"scrub_result": "partially_blocked"}, "DND_SCRUB"),
    ({"scrub_result": None, "scrub_checked_at": None}, "DND_SCRUB"),
    ({"scrub_checked_at": NOW - timedelta(hours=25)}, "DND_SCRUB"),
    ({"now": datetime(2026, 12, 7, 3, 0, tzinfo=timezone.utc)}, "CALLING_HOURS"),   # 08:30 IST
    ({"now": datetime(2026, 12, 7, 15, 31, tzinfo=timezone.utc)}, "CALLING_HOURS"),  # 21:01 IST
    ({"window_end": time(10, 0)}, "CALLING_HOURS"),  # campaign window narrower than TRAI
    ({"suppressed": True}, "SUPPRESSION"),
    ({"destination": ""}, "SUPPRESSION"),
    ({"disclosure_notice_version": None}, "AI_DISCLOSURE"),
])
def test_each_gate_blocks_on_its_own(over, gate):
    res = oc.evaluate(_all_pass(**over))
    assert not res.allowed and gate in res.failures


def test_window_can_not_be_widened_past_trai_hours():
    ctx = _all_pass(window_start=time(6, 0), window_end=time(23, 0),
                    now=datetime(2026, 12, 7, 16, 0, tzinfo=timezone.utc))  # 21:30 IST
    assert "CALLING_HOURS" in oc.evaluate(ctx).failures


def test_service_calls_need_160_series():
    assert oc.evaluate(_all_pass(purpose="service", caller_id="+91 1600 123 456")).allowed
    assert not oc.evaluate(_all_pass(purpose="service", caller_id="1401234567")).allowed


def test_evidence_load_errors_fail_closed():
    res = oc.evaluate(_all_pass(load_errors=["ProgrammingError"]))
    assert {"DLT_DECLARED", "CONSENT_REGISTRY", "DND_SCRUB", "SUPPRESSION"} <= set(res.failures)


def test_normalize_destination():
    assert oc.normalize_destination("98765 43210") == "+919876543210"
    assert oc.normalize_destination("09876543210") == "+919876543210"
    assert oc.normalize_destination("+91-98765-43210") == "+919876543210"


@pytest.mark.asyncio
async def test_enforce_blocks_and_audits_with_a_failing_db():
    class FailingDB:
        def __init__(self):
            self.statements = []

        async def execute(self, stmt, params=None):
            self.statements.append(str(stmt))
            raise RuntimeError("no such table")

    db = FailingDB()
    res = await oc.enforce(db, "61e683cf-9584-408c-a73f-019c50b967de", "9876543210", "1401234567",
                           "promotional", "tpl", path="test")
    assert not res.allowed
    assert any("outbound_gate_blocked" in s for s in db.statements)


# ---- migration 00018 (static) ------------------------------------------------------
def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8").replace("\r\n", "\n")


def _block(text: str) -> str:
    return text[text.index(BLOCK_START):text.index(BLOCK_END) + len(BLOCK_END)]


def test_full_schema_carries_the_same_block():
    assert _block(_read(MIGRATION)) == _block(_read(FULL))


def test_migration_is_additive_only():
    sql = _read(MIGRATION)
    code = "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))
    assert not re.search(r"\bDROP\s+(TABLE|COLUMN|SCHEMA|INDEX)\b", code, re.I)
    assert not re.search(r"\bTRUNCATE\b", code, re.I)
    assert "cron.schedule" not in code  # no automatic deletion job


def test_destructive_functions_default_to_dry_run():
    sql = _read(MIGRATION)
    assert "compliance_erase_request(\n    p_request_id UUID,\n    p_dry_run BOOLEAN DEFAULT TRUE" in sql
    assert "compliance_retention_purge(p_dry_run BOOLEAN DEFAULT TRUE)" in sql
    assert "auto_delete_enabled BOOLEAN NOT NULL DEFAULT FALSE" in sql


def test_security_definer_functions_pin_search_path_and_are_revoked():
    sql = _read(MIGRATION)
    for m in re.finditer(r"CREATE OR REPLACE FUNCTION public\.(\w+)\s*\(", sql):
        name = m.group(1)
        rest = sql[m.start():]
        opening = re.search(r"\$\$", rest)
        header = rest[:opening.start()]
        assert "SET search_path = ''" in header, name
        if "SECURITY DEFINER" in header:
            assert re.search(rf"REVOKE ALL ON FUNCTION public\.{name}\(.*?\) FROM PUBLIC, anon, authenticated;", sql), name


def test_new_tables_have_rls_and_no_browser_access():
    sql = _read(MIGRATION)
    revoke = sql[sql.index("REVOKE ALL ON public.compliance_events"):]
    revoke = revoke[:revoke.index("FROM anon, authenticated;")]
    for table in ("compliance_events", "call_consents", "data_erasure_requests", "data_retention_policies",
                  "personal_data_inventory", "contact_consents", "dlt_declarations", "dnd_scrub_results"):
        assert re.search(rf"ALTER TABLE public\.{table}\s+ENABLE ROW LEVEL SECURITY;", sql), table
        assert f"public.{table}" in revoke, table


def test_event_types_match_the_voice_engine():
    sql = _read(MIGRATION)
    voice_engine = ROOT.parent / "jarvis-voice-engine" / "app" / "compliance" / "recorder.py"
    if not voice_engine.exists():
        pytest.skip("voice engine not next to backend")
    types = set(re.findall(r'"([a-z_]+)"', voice_engine.read_text(encoding="utf-8").split("EVENT_TYPES = frozenset({")[1].split("})")[0]))
    check = sql[sql.index("event_type TEXT NOT NULL CHECK"):sql.index("source TEXT NOT NULL DEFAULT 'backend'")]
    missing = [t for t in types if f"'{t}'" not in check]
    assert not missing
