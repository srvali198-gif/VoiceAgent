"""Internal knowledge retrieval for the voice engine: service-key auth, response shape, Telugu/Hindi expansion."""

from types import SimpleNamespace
from uuid import uuid4

import httpx

from app.api.v1.internal import knowledge_retrieve as kr
from app.core.config import settings


def test_expand_query():
    assert "fee" in kr.expand_query("ఫీజు ఎంత?")
    assert "location" in kr.expand_query("ఆఫీస్ ఎక్కడ ఉంది?") and "fee" not in kr.expand_query("ఆఫీస్ ఎక్కడ ఉంది?")
    assert "job" in kr.expand_query("नौकरी मिलेगी?")
    assert kr.expand_query("What is the fee?") == "What is the fee?"


async def test_retrieve_shape_and_auth(monkeypatch):
    from app.db.session import get_db
    from app.main import app

    monkeypatch.setattr(settings, "INTERNAL_SERVICE_KEY", "svc-key")
    seen = {}

    async def fake_search(organization_id, query, top_k, category, match_threshold, db):
        seen.update(query=query, threshold=match_threshold)
        return [SimpleNamespace(id=uuid4(), document_id=uuid4(), document_title="oneID", category="general",
                                content="Okta fee Rs 2,00,000", metadata={}, similarity=1.3)]

    monkeypatch.setattr(kr, "search_knowledge_chunks", fake_search)

    async def _db():
        yield None

    app.dependency_overrides[get_db] = _db
    org = str(uuid4())
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            body = {"query": "ఫీజు ఎంత?", "organization_id": org, "agent_id": "a1", "top_k": 3, "match_threshold": 0.75}
            assert (await c.post("/api/v1/internal/knowledge/retrieve", json=body)).status_code in (401, 403)
            r = await c.post("/api/v1/internal/knowledge/retrieve", json=body, headers={"X-Internal-Service-Key": "svc-key"})
            assert r.status_code == 200
            item = r.json()["items"][0]
            assert item["organization_id"] == org and item["agent_id"] == "a1" and item["score"] == 1.0
            assert "fee" in seen["query"] and seen["threshold"] == 0.45
    finally:
        app.dependency_overrides.clear()
