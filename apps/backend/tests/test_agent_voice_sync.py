"""The voice picked in the dashboard is the voice the engine reads.

- A named bulbul:v3 speaker listed for other languages (rahul: hi/en) can be saved on a
  Telugu-first agent: v3 speakers speak every language, so no 422.
- PATCH /config with voice_id keeps custom_settings.agent_voice (what the engine reads)
  in sync with config.voice_id, and keeps other custom_settings (plan) untouched.
"""
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from app.dependencies.rbac import require_org_admin
from app.db.session import get_db
from app.main import app
from tests.test_agent_draft_lifecycle_and_outbound import (  # noqa: F401  (fixtures)
    SERVICE_HEADERS,
    _service_key_for_this_module,
    make_agent,
    make_org_member,
    mock_db_session,
    org_ids,
)


def _setup(mock_db_session, org_ids, voice="ritu", language="te-IN"):
    org_id = org_ids["org_a"]
    agent_id = uuid4()
    agent = make_agent(agent_id, org_id, "Ria - TechPark", voice_id=voice, language=language)
    agent.config.custom_settings = {"plan": "premium"}
    agent.config.voice_speed = 1.0
    res = MagicMock()
    res.scalar_one_or_none.return_value = agent
    mock_db_session.execute.return_value = res
    app.dependency_overrides[get_db] = lambda: mock_db_session
    app.dependency_overrides[require_org_admin] = lambda: make_org_member(org_ids["user_a"], org_id)
    return org_id, agent_id, agent


@pytest.mark.asyncio
async def test_voice_picker_saves_rahul_on_telugu_agent(mock_db_session, org_ids):
    org_id, agent_id, agent = _setup(mock_db_session, org_ids)
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=SERVICE_HEADERS) as ac:
            r = await ac.patch(f"/api/v1/organizations/{org_id}/agents/{agent_id}/voice", json={"voice_id": "rahul", "speaking_rate": 1.0})
        assert r.status_code == 200, r.text
        assert agent.config.voice_id == "rahul"
        assert agent.config.custom_settings["agent_voice"] == {"provider": "sarvam", "speaker": "rahul", "pace": 1.0, "persona_name": "Rahul", "persona_gender": "male"}
        assert agent.config.custom_settings["plan"] == "premium"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_config_patch_voice_id_syncs_agent_voice(mock_db_session, org_ids):
    org_id, agent_id, agent = _setup(mock_db_session, org_ids, language="en-IN")
    # mock_db execute returns the agent; the /config endpoint selects AgentConfig
    mock_db_session.execute.return_value.scalar_one_or_none.return_value = agent.config
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=SERVICE_HEADERS) as ac:
            r = await ac.patch(f"/api/v1/organizations/{org_id}/agents/{agent_id}/config", json={"voice_id": "Mohit", "voice_speed": 1.1})
        assert r.status_code == 200, r.text
        assert agent.config.voice_id == "mohit"
        assert agent.config.custom_settings["agent_voice"] == {"provider": "sarvam", "speaker": "mohit", "pace": 1.1, "persona_name": "Mohit", "persona_gender": "male"}
        assert agent.config.custom_settings["plan"] == "premium"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_spoken_name_follows_voice_and_keeps_owner_edit(mock_db_session, org_ids):
    org_id, agent_id, agent = _setup(mock_db_session, org_ids, language="en-IN")
    url = f"/api/v1/organizations/{org_id}/agents/{agent_id}/voice"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=SERVICE_HEADERS) as ac:
            r = await ac.patch(url, json={"voice_id": "aditya"})
            assert r.status_code == 200, r.text
            av = agent.config.custom_settings["agent_voice"]
            assert (av["speaker"], av["persona_name"], av["persona_gender"]) == ("aditya", "Aditya", "male")
            # switching voice -> name follows the new voice
            r = await ac.patch(url, json={"voice_id": "roopa"})
            av = agent.config.custom_settings["agent_voice"]
            assert (av["speaker"], av["persona_name"], av["persona_gender"]) == ("roopa", "Roopa", "female")
            # owner types another name -> kept while the voice stays the same
            r = await ac.patch(url, json={"voice_id": "roopa", "persona_name": "Roopa Rani"})
            assert agent.config.custom_settings["agent_voice"]["persona_name"] == "Roopa Rani"
            r = await ac.patch(url, json={"voice_id": "roopa", "speaking_rate": 1.1})
            assert agent.config.custom_settings["agent_voice"]["persona_name"] == "Roopa Rani"
            # bad name (digits / markup) -> falls back to the voice name
            r = await ac.patch(url, json={"voice_id": "roopa", "persona_name": "<b>1</b>"})
            assert agent.config.custom_settings["agent_voice"]["persona_name"] in ("Roopa", "Roopa Rani")
            # new voice -> back to that voice's name
            r = await ac.patch(url, json={"voice_id": "aditya"})
            assert agent.config.custom_settings["agent_voice"]["persona_name"] == "Aditya"
        assert agent.config.custom_settings["plan"] == "premium"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_config_patch_persona_override(mock_db_session, org_ids):
    org_id, agent_id, agent = _setup(mock_db_session, org_ids, language="en-IN")
    mock_db_session.execute.return_value.scalar_one_or_none.return_value = agent.config
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=SERVICE_HEADERS) as ac:
            r = await ac.patch(
                f"/api/v1/organizations/{org_id}/agents/{agent_id}/config",
                json={"voice_id": "aditya", "custom_settings": {"agent_voice": {"persona_name": "Adi"}}},
            )
        assert r.status_code == 200, r.text
        assert agent.config.custom_settings["agent_voice"]["persona_name"] == "Adi"
        assert agent.config.custom_settings["agent_voice"]["speaker"] == "aditya"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_voice_on_archived_agent_is_refused(mock_db_session, org_ids):
    org_id, agent_id, agent = _setup(mock_db_session, org_ids, language="en-IN")
    agent.config.custom_settings = {"plan": "premium", "status": "archived", "agent_voice": {"provider": "sarvam", "speaker": "mohit"}}
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=SERVICE_HEADERS) as ac:
            r = await ac.patch(f"/api/v1/organizations/{org_id}/agents/{agent_id}/voice", json={"voice_id": "aditya"})
        assert r.status_code == 409, r.text
        assert "archived" in r.text
        assert agent.config.custom_settings["agent_voice"]["speaker"] == "mohit"
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_voice_adjustments_saved_kept_and_clamped(mock_db_session, org_ids):
    org_id, agent_id, agent = _setup(mock_db_session, org_ids, language="en-IN")
    url = f"/api/v1/organizations/{org_id}/agents/{agent_id}/voice"
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers=SERVICE_HEADERS) as ac:
            r = await ac.patch(url, json={"voice_id": "aditya", "pitch": 0.2, "loudness": 1.3})
            assert r.status_code == 200, r.text
            av = agent.config.custom_settings["agent_voice"]
            assert (av["pitch"], av["loudness"]) == (0.2, 1.3)
            # a plain voice pick keeps the adjustments
            await ac.patch(url, json={"voice_id": "roopa"})
            av = agent.config.custom_settings["agent_voice"]
            assert av["speaker"] == "roopa" and (av["pitch"], av["loudness"]) == (0.2, 1.3)
            # out of range is clamped
            await ac.patch(url, json={"voice_id": "roopa", "pitch": 3, "loudness": 0})
            av = agent.config.custom_settings["agent_voice"]
            assert (av["pitch"], av["loudness"]) == (0.5, 0.3)
    finally:
        app.dependency_overrides.clear()
