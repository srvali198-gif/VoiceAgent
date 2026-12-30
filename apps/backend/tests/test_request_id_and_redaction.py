"""Request ids on responses and logs; generic 500s; secrets and phone numbers masked in logs."""

import logging

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

from app.core.request_context import (
    RequestIdLogFilter,
    SensitiveDataLogFilter,
    redact_sensitive,
)
from app.main import app

_boom_router = APIRouter()


@_boom_router.get("/__test__/boom")
async def _boom():
    raise RuntimeError("database password=hunter2 for +919876543210")


app.include_router(_boom_router)


def test_every_response_has_a_request_id():
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    assert len(resp.headers["x-request-id"]) >= 8


def test_well_formed_incoming_request_id_is_kept_and_junk_is_replaced():
    with TestClient(app) as client:
        kept = client.get("/health", headers={"X-Request-ID": "trace-abc-12345"})
        replaced = client.get("/health", headers={"X-Request-ID": "<script>alert(1)</script>"})
    assert kept.headers["x-request-id"] == "trace-abc-12345"
    assert replaced.headers["x-request-id"] != "<script>alert(1)</script>"


def test_unhandled_error_is_generic_for_client_and_logged_with_request_id(caplog):
    with TestClient(app, raise_server_exceptions=False) as client, caplog.at_level(logging.ERROR):
        resp = client.get("/__test__/boom", headers={"X-Request-ID": "support-ticket-777"})
    assert resp.status_code == 500
    body = resp.json()
    assert body["error"]["code"] == "INTERNAL_SERVER_ERROR"
    assert "hunter2" not in resp.text and "Traceback" not in resp.text and "RuntimeError" not in resp.text
    assert resp.headers["x-request-id"] == "support-ticket-777"
    assert "support-ticket-777" in caplog.text and "RuntimeError" in caplog.text


@pytest.mark.parametrize("raw, must_not_contain", [
    ("caller +919876543210 asked for fees", "9876543210"),
    ("caller 9876543210 asked", "9876543210"),
    ("callback 098765 43210", "98765 43210"),
    ("Authorization: Bearer abc.def-ghi_jkl", "abc.def-ghi_jkl"),
    ("token eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.c2lnbmF0dXJl here", "eyJhbGciOiJFUzI1NiJ9"),
    ("key sb_secret_AbC123xyz in config", "AbC123xyz"),
])
def test_redaction_masks_sensitive_values(raw, must_not_contain):
    assert must_not_contain not in redact_sensitive(raw)


@pytest.mark.parametrize("safe", [
    "org 7a1c2d3e-0000-4000-8000-000000000001 ok",
    "took 1732612345678 ms timestamp",
    "invoice 12345 for 2 minutes",
])
def test_redaction_leaves_ids_and_timestamps_alone(safe):
    assert redact_sensitive(safe) == safe


def test_log_filters_apply_to_formatted_records():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "lead phone %s", ("+919876543210",), None)
    assert SensitiveDataLogFilter().filter(record)
    assert RequestIdLogFilter().filter(record)
    assert "9876543210" not in record.getMessage()
    assert record.getMessage().endswith("3210")
    assert record.request_id == "-"
