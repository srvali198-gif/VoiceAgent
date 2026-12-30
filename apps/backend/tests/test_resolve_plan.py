"""Plan (standard | premium) returned by resolve-did for TTS routing and the Exotel account."""

from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from app.api.v1.internal.telephony import _resolve_plan
from app.schemas.telephony import DIDResolveResponse


def _db_returning(plan):
    res = MagicMock()
    res.scalar_one_or_none.return_value = plan
    db = MagicMock()
    db.execute = AsyncMock(return_value=res)
    return db


@pytest.mark.asyncio
async def test_wallet_premium_gives_premium():
    assert await _resolve_plan(_db_returning("premium"), uuid4(), {}) == "premium"


@pytest.mark.asyncio
async def test_wallet_standard_or_missing_gives_standard():
    assert await _resolve_plan(_db_returning("standard"), uuid4(), {}) == "standard"
    assert await _resolve_plan(_db_returning(None), uuid4(), {}) == "standard"
    assert await _resolve_plan(_db_returning("gold"), uuid4(), None) == "standard"


@pytest.mark.asyncio
async def test_agent_pin_wins_over_wallet():
    db = _db_returning("standard")
    assert await _resolve_plan(db, uuid4(), {"plan": "Premium"}) == "premium"
    db.execute.assert_not_called()


@pytest.mark.asyncio
async def test_db_error_falls_back_to_standard():
    db = MagicMock()
    db.execute = AsyncMock(side_effect=RuntimeError("db down"))
    assert await _resolve_plan(db, uuid4(), {}) == "standard"


def test_response_defaults_to_standard():
    assert DIDResolveResponse.model_fields["plan"].default == "standard"
