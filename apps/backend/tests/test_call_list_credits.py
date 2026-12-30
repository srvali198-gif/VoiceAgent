"""Call list extras: agent name and credits used per call."""
import asyncio
from types import SimpleNamespace
from uuid import uuid4

from app.api.v1.calls import _agent_names_and_credits


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows


class _FakeDb:
    def __init__(self, *results):
        self._results = list(results)

    async def execute(self, _stmt):
        return _Rows(self._results.pop(0))


def test_agent_names_and_net_credits_per_call():
    org, agent, c1, c2 = uuid4(), uuid4(), uuid4(), uuid4()
    calls = [SimpleNamespace(id=c1, agent_id=agent), SimpleNamespace(id=c2, agent_id=None)]
    # Call c1: charged 3 min at Rs 5 (-1500 paise), refunded Rs 5 (+500).
    db = _FakeDb([(agent, "Ria - TechPark")], [(c1, -1000, 3)])
    names, credits = asyncio.run(_agent_names_and_credits(db, org, calls))
    assert names == {agent: "Ria - TechPark"}
    assert credits == {c1: (1000, 3)}
    assert c2 not in credits


def test_lookup_failure_never_breaks_the_list():
    class _Broken:
        async def execute(self, _stmt):
            raise RuntimeError("db down")

    calls = [SimpleNamespace(id=uuid4(), agent_id=uuid4())]
    assert asyncio.run(_agent_names_and_credits(_Broken(), uuid4(), calls)) == ({}, {})
