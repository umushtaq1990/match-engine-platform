"""Unit tests for app.chatbot.mcp_server -- mocks app.chatbot.tools'
functions and app.chatbot.mcp_server.SessionLocal, so these run with no live
DB/Neo4j/MCP transport needed (the actual stdio server + live DB/Neo4j is
exercised by app/chatbot/eval/run_mcp_smoke_test.py instead, same split as
tests/chatbot/test_llamaindex_retriever.py's unit/live-script division).

Starts with `pytest.importorskip("mcp")`: the `mcp` package is intentionally
NOT in requirements-dev.txt (it force-upgrades starlette, breaking the
fastapi pin shared services need -- see mcp_server.py's module docstring),
so these tests skip cleanly in the shared dev venv/CI's lint-and-test job,
the same already-established environment-dependent-skip precedent this exact
test directory uses for DB-unavailable tests. They genuinely run (not just
skip) inside the golden-drilldown container or a venv with `mcp` installed.
"""
import asyncio
import inspect

import pytest

mcp_pkg = pytest.importorskip("mcp")

from app.chatbot import mcp_server  # noqa: E402  (import after importorskip, by design)
from app.chatbot.retrieval import RetrievedChunk  # noqa: E402


class _FakeSession:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def _patch_session(monkeypatch):
    fake_session = _FakeSession()
    monkeypatch.setattr(mcp_server, "SessionLocal", lambda: fake_session)
    return fake_session


def test_no_wrapper_exposes_a_role_parameter():
    """The single most important assertion in this file -- see mcp_server.py's
    module docstring on why role must never be an MCP tool argument."""
    for fn in (
        mcp_server.search_knowledge_base, mcp_server.lookup_structured_data,
        mcp_server.lookup_graph_context, mcp_server.rank_by_criteria,
    ):
        assert "role" not in inspect.signature(fn).parameters


def test_search_knowledge_base_passes_fixed_role_and_serializes_chunks(monkeypatch):
    fake_session = _patch_session(monkeypatch)
    calls = []

    def _chunk(chunk_id):
        return RetrievedChunk(
            chunk_id=chunk_id, text="some text", source_type="skill",
            source_entity_id=1, tags=[], is_fresh=True,
        )

    def fake_search_knowledge_base(session, role, query, top_k=5):
        calls.append((session, role, query, top_k))
        return [_chunk(1), _chunk(2)]

    monkeypatch.setattr(mcp_server.tools, "search_knowledge_base", fake_search_knowledge_base)

    result = mcp_server.search_knowledge_base("python skills", top_k=3)

    assert calls == [(fake_session, mcp_server._ROLE, "python skills", 3)]
    assert result == [
        {"chunk_id": 1, "text": "some text", "source_type": "skill", "source_entity_id": 1,
         "tags": [], "is_fresh": True},
        {"chunk_id": 2, "text": "some text", "source_type": "skill", "source_entity_id": 1,
         "tags": [], "is_fresh": True},
    ]
    assert fake_session.closed is True


def test_search_knowledge_base_default_top_k(monkeypatch):
    _patch_session(monkeypatch)
    calls = []
    monkeypatch.setattr(
        mcp_server.tools, "search_knowledge_base",
        lambda session, role, query, top_k=5: calls.append((role, query, top_k)) or [],
    )

    mcp_server.search_knowledge_base("anything")

    assert calls == [(mcp_server._ROLE, "anything", 5)]


def test_lookup_structured_data_passes_fixed_role_and_args_through(monkeypatch):
    fake_session = _patch_session(monkeypatch)
    calls = []

    def fake_lookup(session, role, entity_type, entity_id=None, entity_name=None):
        calls.append((session, role, entity_type, entity_id, entity_name))
        return {"candidate_id": entity_id, "full_name": "Test Person"}

    monkeypatch.setattr(mcp_server.tools, "lookup_structured_data", fake_lookup)

    result = mcp_server.lookup_structured_data("candidate", entity_id=42)

    assert calls == [(fake_session, mcp_server._ROLE, "candidate", 42, None)]
    assert result == {"candidate_id": 42, "full_name": "Test Person"}
    assert fake_session.closed is True


def test_lookup_graph_context_passes_fixed_role_and_args_through(monkeypatch):
    fake_session = _patch_session(monkeypatch)
    calls = []

    def fake_lookup_graph(session, role, entity_type, entity_id):
        calls.append((session, role, entity_type, entity_id))
        return {"related": []}

    monkeypatch.setattr(mcp_server.tools, "lookup_graph_context", fake_lookup_graph)

    result = mcp_server.lookup_graph_context("job", entity_id=7)

    assert calls == [(fake_session, mcp_server._ROLE, "job", 7)]
    assert result == {"related": []}
    assert fake_session.closed is True


def test_rank_by_criteria_passes_fixed_role_and_args_through(monkeypatch):
    fake_session = _patch_session(monkeypatch)
    calls = []

    def fake_rank(session, role, entity_type, required_skills, min_years_experience=None, top_k=5):
        calls.append((session, role, entity_type, required_skills, min_years_experience, top_k))
        return {"entity_type": entity_type, "matched_skill_names": required_skills, "ranked": []}

    monkeypatch.setattr(mcp_server.tools, "rank_by_criteria", fake_rank)

    result = mcp_server.rank_by_criteria("candidate", ["Python", "AWS"], min_years_experience=3)

    assert calls == [(fake_session, mcp_server._ROLE, "candidate", ["Python", "AWS"], 3, 5)]
    assert result == {"entity_type": "candidate", "matched_skill_names": ["Python", "AWS"], "ranked": []}
    assert fake_session.closed is True


def test_all_four_tools_are_registered_with_descriptions():
    registered = asyncio.run(mcp_server.mcp.list_tools())
    names = {t.name for t in registered}
    assert names == {
        "search_knowledge_base", "lookup_structured_data", "lookup_graph_context", "rank_by_criteria",
    }
    for t in registered:
        assert t.description
