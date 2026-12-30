"""
Edu-Voice-Platform — PostgreSQL Migration Runner & Schema Validator
Applies migrations 00001 through 00010 sequentially against local test PostgreSQL instance.
"""

import sys
import os
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

LOCAL_PG_HOST = "127.0.0.1"
LOCAL_PG_PORT = 5433
LOCAL_PG_USER = "postgres"
LOCAL_PG_DB = "postgres"

def run_migrations():
    print(f"Connecting to local isolated PostgreSQL at {LOCAL_PG_HOST}:{LOCAL_PG_PORT}/{LOCAL_PG_DB}...")
    # Strict boundary guard: ensure we NEVER connect to remote/production
    assert LOCAL_PG_HOST in ("127.0.0.1", "localhost"), "Host must be localhost"
    assert LOCAL_PG_PORT == 5433, "Port must be isolated test port 5433"
    
    conn = psycopg2.connect(
        host=LOCAL_PG_HOST,
        port=LOCAL_PG_PORT,
        user=LOCAL_PG_USER,
        dbname=LOCAL_PG_DB,
    )
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    cursor = conn.cursor()

    # Clean schema for reproducible validation
    print("Resetting public and auth schemas for clean test execution...")
    cursor.execute("DROP SCHEMA IF EXISTS public CASCADE;")
    cursor.execute("DROP SCHEMA IF EXISTS auth CASCADE;")
    cursor.execute("CREATE SCHEMA public;")
    cursor.execute("GRANT ALL ON SCHEMA public TO postgres;")
    cursor.execute("GRANT ALL ON SCHEMA public TO public;")

    # Setup Supabase mock roles and auth schema
    print("Setting up Supabase auth mock roles and schema...")
    cursor.execute("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                CREATE ROLE anon NOLOGIN;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                CREATE ROLE authenticated NOLOGIN;
            END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
                CREATE ROLE service_role NOLOGIN;
            END IF;
        END $$;

        CREATE SCHEMA IF NOT EXISTS auth;
        CREATE TABLE IF NOT EXISTS auth.users (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            email TEXT,
            raw_app_meta_data JSONB DEFAULT '{}'::jsonb,
            raw_user_meta_data JSONB DEFAULT '{}'::jsonb,
            created_at TIMESTAMPTZ DEFAULT NOW(),
            updated_at TIMESTAMPTZ DEFAULT NOW()
        );
        CREATE OR REPLACE FUNCTION auth.uid() RETURNS UUID AS $$
            SELECT NULLIF(current_setting('request.jwt.claim.sub', true), '')::UUID;
        $$ LANGUAGE sql STABLE;
        CREATE OR REPLACE FUNCTION auth.role() RETURNS TEXT AS $$
            SELECT COALESCE(NULLIF(current_setting('request.jwt.claim.role', true), ''), 'authenticated')::TEXT;
        $$ LANGUAGE sql STABLE;
    """)

    migrations_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "..", "database", "migrations"))
    if not os.path.isdir(migrations_dir):
        migrations_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "migrations"))
    migration_files = [
        "00001_extensions_and_helpers.sql",
        "00002_organizations_and_users.sql",
        "00003_agents_and_telephony.sql",
        "00004_knowledge_and_rag.sql",
        "00005_calls_and_voice.sql",
        "00006_leads_and_followups.sql",
        "00007_usage_and_audit.sql",
        "00008_row_level_security.sql",
        "00009_whatsapp_automation.sql",
        "00010_call_identity_uniqueness.sql",
        "00011_application_database_role.sql",
        "00011_call_handoffs.sql",
        "00012_outbound_campaigns.sql",
        "00013_whatsapp_v2_conversations_and_templates.sql",
    ]

    print("\n--- Applying Migrations 00001 through 00013 ---")
    for mf in migration_files:
        fpath = os.path.join(migrations_dir, mf)
        print(f"Applying {mf}...")
        with open(fpath, "r", encoding="utf-8") as f:
            sql = f.read()
        cursor.execute(sql)
        print(f"  [OK] {mf} applied successfully.")

    print("\n--- Validating Schema Integrity ---")
    # Verify tables
    expected_tables = [
        "organizations", "profiles", "organization_members", "agents", "agent_configs",
        "phone_numbers", "phone_assignments", "knowledge_documents", "knowledge_chunks",
        "calls", "call_transcripts", "call_summaries", "leads", "followups",
        "usage_records", "audit_logs", "whatsapp_integrations", "whatsapp_delivery_intents",
        "whatsapp_messages", "call_handoffs", "campaigns", "campaign_recipients",
        "outbound_attempts", "suppression_records", "whatsapp_templates", "whatsapp_conversations"
    ]
    cursor.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = 'public' AND table_type = 'BASE TABLE';
    """)
    created_tables = {row[0] for row in cursor.fetchall()}
    for t in expected_tables:
        assert t in created_tables, f"Table {t} was not created!"
        print(f"  [OK] Table '{t}' exists.")

    # Verify constraints on calls
    cursor.execute("""
        SELECT conname, contype, confdeltype
        FROM pg_constraint
        WHERE conrelid = 'public.calls'::regclass;
    """)
    constraints = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
    print(f"\nConstraints on calls: {list(constraints.keys())}")

    # Check composite uniqueness
    assert "uq_calls_org_provider_call_id" in constraints, "uq_calls_org_provider_call_id constraint missing!"
    assert constraints["uq_calls_org_provider_call_id"][0] == "u", "uq_calls_org_provider_call_id must be UNIQUE constraint"
    print("  [OK] uq_calls_org_provider_call_id exists as UNIQUE constraint.")

    # Check that legacy single-column unique constraint is dropped
    assert "calls_provider_call_id_key" not in constraints, "Legacy calls_provider_call_id_key still exists!"
    print("  [OK] Legacy calls_provider_call_id_key single-column constraint is dropped.")

    # Check foreign keys on calls are RESTRICT ('r')
    assert "fk_calls_agent_org" in constraints, "fk_calls_agent_org constraint missing!"
    agent_del_action = constraints["fk_calls_agent_org"][1]
    assert agent_del_action == "r", f"fk_calls_agent_org expected confdeltype 'r' (RESTRICT), got '{agent_del_action}'"
    print("  [OK] fk_calls_agent_org is ON DELETE RESTRICT ('r').")

    assert "fk_calls_phone_org" in constraints, "fk_calls_phone_org constraint missing!"
    phone_del_action = constraints["fk_calls_phone_org"][1]
    assert phone_del_action == "r", f"fk_calls_phone_org expected confdeltype 'r' (RESTRICT), got '{phone_del_action}'"
    print("  [OK] fk_calls_phone_org is ON DELETE RESTRICT ('r').")

    # Check that redundant index is NOT present
    cursor.execute("""
        SELECT indexname FROM pg_indexes
        WHERE schemaname = 'public' AND tablename = 'calls' AND indexname = 'idx_calls_org_provider_call_id';
    """)
    redundant_idx = cursor.fetchall()
    assert len(redundant_idx) == 0, f"Redundant index idx_calls_org_provider_call_id found: {redundant_idx}"
    print("  [OK] Redundant duplicate index idx_calls_org_provider_call_id is absent.")

    print("\n--- Testing Migration 00010 DOWN (Rollback) ---")
    down_path = os.path.join(migrations_dir, "00010_call_identity_uniqueness_down.sql")
    with open(down_path, "r", encoding="utf-8") as f:
        down_sql = f.read()
    cursor.execute(down_sql)
    print("  [OK] 00010 DOWN migration applied successfully.")

    # Verify rollback state
    cursor.execute("""
        SELECT conname, contype, confdeltype
        FROM pg_constraint
        WHERE conrelid = 'public.calls'::regclass;
    """)
    down_constraints = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
    assert "uq_calls_org_provider_call_id" not in down_constraints, "uq_calls_org_provider_call_id should be removed after down migration"
    assert "calls_provider_call_id_key" in down_constraints, "calls_provider_call_id_key should be restored after down migration"
    assert down_constraints["fk_calls_agent_org"][1] == "n", "fk_calls_agent_org should be SET NULL ('n') after down migration"
    print("  [OK] Down migration verified: constraint removed, legacy constraints restored.")

    print("\n--- Testing Re-application of Migration 00010 (Idempotency) ---")
    up_path = os.path.join(migrations_dir, "00010_call_identity_uniqueness.sql")
    with open(up_path, "r", encoding="utf-8") as f:
        up_sql = f.read()
    cursor.execute(up_sql)
    print("  [OK] 00010 UP migration re-applied successfully.")

    # Re-verify constraints
    cursor.execute("""
        SELECT conname, contype, confdeltype
        FROM pg_constraint
        WHERE conrelid = 'public.calls'::regclass;
    """)
    reup_constraints = {row[0]: (row[1], row[2]) for row in cursor.fetchall()}
    assert "uq_calls_org_provider_call_id" in reup_constraints
    assert reup_constraints["fk_calls_agent_org"][1] == "r"
    assert reup_constraints["fk_calls_phone_org"][1] == "r"
    print("  [OK] Idempotent re-application verified successfully.")

    cursor.close()
    conn.close()
    print("\n>>> ALL MIGRATIONS 00001 - 00010 PASSED VALIDATION WITH ZERO ERRORS <<<")

if __name__ == "__main__":
    run_migrations()
