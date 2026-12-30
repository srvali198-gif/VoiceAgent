"""Cross-tenant access fixes: handoff counselor ids and WhatsApp idempotency keys are org-scoped."""

from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.db.models.handoff import HandoffCounselor, OrganizationHandoffConfig
from app.db.models.organization import OrganizationMember
from app.db.models.whatsapp import WhatsAppMessage
from app.db.session import get_db
from app.dependencies.rbac import require_org_admin
from app.main import app

ORG_A = UUID("a1000000-0000-0000-0000-000000000001")
ORG_B = UUID("b2000000-0000-0000-0000-000000000002")
FOREIGN_COUNSELOR_ID = UUID("c3000000-0000-0000-0000-000000000003")


class _Scalars:
    def __init__(self, items):
        self._items = items

    def first(self):
        return self._items[0] if self._items else None

    def all(self):
        return self._items


class _Result:
    def __init__(self, items=None, rows=None):
        self._items = items or []
        self._rows = rows or []

    def scalars(self):
        return _Scalars(self._items)

    def all(self):
        return self._rows

    def scalar_one_or_none(self):
        return self._items[0] if self._items else None


class _StopAfterCommit(Exception):
    pass


@pytest.fixture(autouse=True)
def _clear_overrides():
    yield
    app.dependency_overrides.clear()


def test_group_update_cannot_edit_another_orgs_counselor():
    foreign = HandoffCounselor(
        id=FOREIGN_COUNSELOR_ID, organization_id=ORG_B, name="Org B Counselor",
        phone_number="+919800000001", department="Admissions", active=True,
    )
    db = AsyncMock()
    db.add = MagicMock()
    db.flush = AsyncMock()
    db.get = AsyncMock(return_value=foreign)
    db.commit = AsyncMock(side_effect=_StopAfterCommit())
    db.execute.side_effect = [
        _Result(rows=[]),                                                     # org DIDs
        _Result(items=[OrganizationHandoffConfig(id=uuid4(), organization_id=ORG_A)]),  # config
        _Result(items=[]),                                                    # group by name
        _Result(),                                                            # delete members
        _Result(items=[]),                                                    # counselor by phone
    ]
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[require_org_admin] = lambda: OrganizationMember(
        id=uuid4(), organization_id=ORG_A, user_id=uuid4(), role="admin"
    )

    with TestClient(app) as client, pytest.raises(_StopAfterCommit):
        client.put(
            f"/api/v1/organizations/{ORG_A}/handoff/group",
            json={
                "name": "Admissions Team",
                "members": [{
                    "counselor_id": str(FOREIGN_COUNSELOR_ID),
                    "name": "Hijacked Name",
                    "phone_number": "+919876543210",
                    "priority_order": 1,
                    "active": True,
                }],
            },
        )

    # Org B's counselor is untouched, and the member added belongs to org A.
    assert foreign.name == "Org B Counselor" and foreign.phone_number == "+919800000001"
    added = [call.args[0] for call in db.add.call_args_list]
    new_counselors = [a for a in added if isinstance(a, HandoffCounselor)]
    assert new_counselors and all(c.organization_id == ORG_A for c in new_counselors)


@pytest.mark.asyncio
async def test_whatsapp_idempotency_key_of_another_org_is_not_returned(client):
    other_orgs_message = WhatsAppMessage(id=uuid4(), organization_id=ORG_B, idempotency_key="shared-key")
    db = AsyncMock()
    db.execute.return_value = _Result(items=[other_orgs_message])
    app.dependency_overrides[get_db] = lambda: db

    resp = await client.post(
        f"/api/v1/organizations/{ORG_A}/whatsapp/messages",
        json={"recipient_phone": "+919876543210", "topic": "fees", "idempotency_key": "shared-key"},
        headers={"X-Internal-Service-Key": settings.INTERNAL_SERVICE_KEY},
    )
    assert resp.status_code == 409
    assert str(ORG_B) not in resp.text and str(other_orgs_message.id) not in resp.text


@pytest.mark.asyncio
async def test_backend_telephony_websocket_closes_cleanly():
    from starlette.websockets import WebSocketDisconnect

    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as exc:
            with client.websocket_connect("/ws/telephony/stream") as ws:
                ws.receive_text()
    assert exc.value.code == 1011
