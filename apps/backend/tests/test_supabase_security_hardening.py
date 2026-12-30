"""Static checks on the Supabase schema: SECURITY DEFINER grants and cross-org isolation.

These read the SQL files (no database needed). The live-database version of the
isolation check is scripts/verify_cross_org_isolation.sql, run in the Supabase
SQL Editor (it rolls itself back).
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
FULL = ROOT / "migrations" / "supabase_init_full_schema.sql"
HARDENING = ROOT / "migrations" / "00017_security_advisor_hardening.sql"
VERIFY = ROOT / "scripts" / "verify_cross_org_isolation.sql"

BLOCK_START = "-- >>> security-advisor-hardening"
BLOCK_END = "-- <<< security-advisor-hardening"

TRIGGER_FUNCTIONS = ["handle_updated_at", "handle_new_auth_user"]
ORG_RPCS = ["get_auth_user_org_ids", "has_org_role", "create_organization_with_owner", "match_knowledge_chunks"]


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def _block(text: str) -> str:
    start, end = text.index(BLOCK_START), text.index(BLOCK_END)
    return text[start:end + len(BLOCK_END)]


def _security_definer_functions(sql: str) -> dict[str, str]:
    """Map function name -> full CREATE FUNCTION text, for SECURITY DEFINER functions."""
    found = {}
    for m in re.finditer(r"CREATE OR REPLACE FUNCTION public\.(\w+)\s*\(", sql, re.I):
        name = m.group(1)
        rest = sql[m.start():]
        # Statement = header + dollar-quoted body + trailing clauses up to the next ';'.
        opening = re.search(r"\$(\w*)\$", rest)
        tag = opening.group(0)
        closing = rest.index(tag, opening.end())
        text = rest[: rest.index(";", closing) + 1]
        if re.search(r"SECURITY\s+DEFINER", text, re.I):
            found[name] = text
    return found


@pytest.fixture(scope="module")
def full_sql() -> str:
    return _read(FULL)


@pytest.fixture(scope="module")
def hardening_sql() -> str:
    return _read(HARDENING)


def test_full_schema_and_follow_up_migration_carry_the_same_block(full_sql, hardening_sql):
    assert _block(full_sql) == _block(hardening_sql)


def test_hardening_runs_after_call_leads_exists_and_inside_the_transaction(full_sql):
    create_call_leads = full_sql.index("create table if not exists public.call_leads")
    block = full_sql.index(BLOCK_START)
    commit = full_sql.rindex("COMMIT;")
    assert create_call_leads < block < commit


def test_follow_up_migration_is_one_transaction(hardening_sql):
    body = re.sub(r"--[^\n]*", "", hardening_sql)
    assert body.strip().startswith("BEGIN;")
    assert body.strip().endswith("COMMIT;")


@pytest.mark.parametrize("fn", TRIGGER_FUNCTIONS)
def test_trigger_functions_cannot_be_called_directly(hardening_sql, fn):
    assert re.search(
        rf"REVOKE ALL ON FUNCTION public\.{fn}\(\) FROM PUBLIC, anon, authenticated;", hardening_sql
    ), fn


def test_supabase_rls_auto_enable_is_revoked_when_present(hardening_sql):
    assert "to_regprocedure('public.rls_auto_enable()')" in hardening_sql
    assert "REVOKE ALL ON FUNCTION public.rls_auto_enable() FROM PUBLIC, anon, authenticated" in hardening_sql


def test_every_security_definer_function_is_closed_to_anon(full_sql):
    definers = _security_definer_functions(full_sql)
    assert set(TRIGGER_FUNCTIONS + ORG_RPCS) <= set(definers), sorted(definers)
    for name in definers:
        assert re.search(
            rf"REVOKE ALL ON FUNCTION public\.{name}\b[^;]*FROM PUBLIC, anon", full_sql
        ), f"{name} is SECURITY DEFINER but anon/PUBLIC keep EXECUTE"


def test_every_security_definer_function_pins_search_path(full_sql):
    for name, text in _security_definer_functions(full_sql).items():
        assert re.search(r"SET search_path", text, re.I), name


@pytest.mark.parametrize("fn", ["get_auth_user_org_ids", "has_org_role", "create_organization_with_owner"])
def test_org_helpers_only_use_the_callers_identity(full_sql, fn):
    text = _security_definer_functions(full_sql)[fn]
    assert "auth.uid()" in text, f"{fn} must be scoped to the caller"


def test_create_organization_requires_a_signed_in_caller(full_sql):
    text = _security_definer_functions(full_sql)["create_organization_with_owner"]
    assert "IF v_user_id IS NULL THEN" in text
    assert "VALUES (v_org_id, v_user_id, 'owner')" in text


def test_knowledge_search_checks_membership_and_refuses_everyone_else(hardening_sql):
    block = _block(hardening_sql)
    fn = block[block.index("CREATE OR REPLACE FUNCTION public.match_knowledge_chunks"):]
    assert "IF v_role = 'service_role' THEN" in fn
    assert "ELSIF v_role = 'authenticated' THEN" in fn
    assert "user_id = auth.uid()" in fn and "organization_id = p_organization_id" in fn
    # Any other role (anon, no JWT, anything unexpected) is refused.
    assert re.search(r"ELSE\s+RAISE EXCEPTION 'Authentication required", fn)
    # Both the chunk and its document must belong to the requested org.
    assert "kc.organization_id = p_organization_id" in fn
    assert "kd.organization_id = p_organization_id" in fn


def test_hardened_knowledge_search_replaces_the_original(full_sql):
    first = full_sql.index("CREATE OR REPLACE FUNCTION public.match_knowledge_chunks")
    last = full_sql.rindex("CREATE OR REPLACE FUNCTION public.match_knowledge_chunks")
    assert first < last, "the hardened version must come after the original"
    assert last > full_sql.index(BLOCK_START)


def test_call_leads_are_tagged_with_an_organization_and_stay_backend_only(hardening_sql):
    block = _block(hardening_sql)
    assert re.search(
        r"ADD COLUMN IF NOT EXISTS organization_id UUID REFERENCES public\.organizations\(id\)", block
    )
    assert "call_leads_org_created_at_idx" in block
    assert "REVOKE ALL ON public.call_leads FROM PUBLIC, anon, authenticated;" in block
    assert "GRANT SELECT, INSERT, UPDATE, DELETE ON public.call_leads TO service_role;" in block


def test_every_org_table_policy_is_scoped_to_the_callers_orgs(full_sql):
    """Each RLS policy on an organization_id table must go through the caller's memberships."""
    bad = []
    for m in re.finditer(r'CREATE POLICY "([^"]+)"\s+ON public\.(\w+)(.*?);', full_sql, re.S | re.I):
        name, table, rest = m.group(1), m.group(2), m.group(3)
        if table in {"profiles", "organizations", "organization_members"}:
            continue
        if not re.search(r"get_auth_user_org_ids\(\)|has_org_role\(|auth\.uid\(\)", rest):
            bad.append(f"{table}: {name}")
    assert not bad, bad


def test_live_isolation_script_rolls_back_and_checks_each_leak():
    sql = _read(VERIFY)
    body = re.sub(r"--[^\n]*", "", sql).strip()
    assert body.startswith("BEGIN;") and body.endswith("ROLLBACK;")
    for leak in [
        "user A can see org B leads",
        "user A can see org B calls",
        "authenticated users can read call_leads",
        "user A can search org B knowledge",
        "user A can insert a lead into org B",
        "user B can see org A leads",
        "anon can read leads",
    ]:
        assert f"LEAK: {leak}" in sql, leak
