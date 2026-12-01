"""Unit tests for app.chatbot.multi_agent -- mocks app.chatbot.tools'
functions, app.chatbot.multi_agent.SessionLocal, and `generate_fn` (a
scripted fake drives the supervisor loop deterministically), so these run
with no live DB/Neo4j/LLM needed. The actual stdio/live-LLM run is exercised
by app/chatbot/eval/run_multi_agent_smoke_test.py instead -- same unit/
live-script split as test_mcp_server.py/run_mcp_smoke_test.py.
"""
import inspect
import json

from app.chatbot import multi_agent
from app.chatbot.retrieval import RetrievedChunk


class _FakeSession:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def _patch_session(monkeypatch):
    fake_session = _FakeSession()
    monkeypatch.setattr(multi_agent, "SessionLocal", lambda: fake_session)
    return fake_session


def _scripted_generate_fn(supervisor_responses, synthesis_response="synthesized answer"):
    """Returns a fake `generate_fn` that pops one scripted JSON string per
    supervisor call (identified by the `response_format` kwarg `_supervise`
    always passes) and returns `synthesis_response` for the one
    non-`response_format` call `_synthesize_answer` makes."""
    responses = list(supervisor_responses)
    calls = []

    def fake(model, prompt, response_format=None, max_tokens=None):
        calls.append({"model": model, "response_format": response_format, "max_tokens": max_tokens})
        if response_format is not None:
            return responses.pop(0)
        return synthesis_response

    fake.calls = calls
    return fake


def test_supervisor_schema_has_no_role_field():
    """The supervisor's JSON-schema output is the only LLM-controlled input
    to this graph -- it must never carry a role-shaped field. See module
    docstring's Security section."""
    assert "role" not in json.dumps(multi_agent._SUPERVISOR_SCHEMA)


def test_no_node_function_exposes_a_role_parameter():
    """role flows in only via run_multi_agent_turn's own parameter, supplied
    by the trusted caller -- no node function reads/sets it from LLM output."""
    for fn in (multi_agent._retrieval_specialist, multi_agent._structured_data_specialist,
               multi_agent._ranking_specialist):
        params = inspect.signature(fn).parameters
        assert "role" not in params


def test_route_from_supervisor_picks_chosen_specialist():
    state = {"hops": 1, "max_hops": 3, "next_specialist": multi_agent.SPECIALIST_RANKING}
    assert multi_agent._route_from_supervisor(state) == multi_agent.SPECIALIST_RANKING


def test_route_from_supervisor_finishes_on_finish_decision():
    state = {"hops": 1, "max_hops": 3, "next_specialist": multi_agent.FINISH}
    assert multi_agent._route_from_supervisor(state) == multi_agent.SYNTHESIZE


def test_route_from_supervisor_finishes_on_hop_cap_even_if_not_finished():
    state = {"hops": 3, "max_hops": 3, "next_specialist": multi_agent.SPECIALIST_RETRIEVAL}
    assert multi_agent._route_from_supervisor(state) == multi_agent.SYNTHESIZE


def test_retrieval_specialist_passes_fixed_role_and_records_trace(monkeypatch):
    _patch_session(monkeypatch)
    calls = []

    def fake_search(session, role, query, top_k=5):
        calls.append((role, query, top_k))
        return [RetrievedChunk(
            chunk_id=1, text="python skill", source_type="skill", source_entity_id=1, tags=[],
            is_fresh=True,
        )]

    monkeypatch.setattr(multi_agent.tools, "search_knowledge_base", fake_search)

    state = {
        "question": "what skills exist", "role": "employer", "next_arguments": {"query": "python"},
        "specialist_calls": [],
    }
    result = multi_agent._retrieval_specialist(_FakeSession(), state)

    assert calls == [("employer", "python", 5)]
    assert result["specialist_calls"] == [{
        "specialist": multi_agent.SPECIALIST_RETRIEVAL, "arguments": {"query": "python"},
        "result": [{"chunk_id": 1, "text": "python skill", "source_type": "skill"}],
    }]


def test_structured_data_specialist_passes_fixed_role_and_args(monkeypatch):
    calls = []

    def fake_lookup(session, role, entity_type, entity_id=None, entity_name=None):
        calls.append((role, entity_type, entity_id, entity_name))
        return {"candidate_id": entity_id, "full_name": "Test Person"}

    monkeypatch.setattr(multi_agent.tools, "lookup_structured_data", fake_lookup)

    state = {
        "role": "admin", "next_arguments": {"entity_type": "candidate", "entity_id": 7},
        "specialist_calls": [],
    }
    result = multi_agent._structured_data_specialist(_FakeSession(), state)

    assert calls == [("admin", "candidate", 7, None)]
    assert result["specialist_calls"][0]["result"] == {"candidate_id": 7, "full_name": "Test Person"}


def test_structured_data_specialist_relationship_flag_calls_graph_context(monkeypatch):
    calls = []
    monkeypatch.setattr(multi_agent.tools, "lookup_structured_data", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("lookup_structured_data should not be called for a relationship request"),
    ))

    def fake_graph(session, role, entity_type, entity_id):
        calls.append((role, entity_type, entity_id))
        return {"related": ["candidate 9"]}

    monkeypatch.setattr(multi_agent.tools, "lookup_graph_context", fake_graph)

    state = {
        "role": "admin", "next_arguments": {"entity_type": "candidate", "entity_id": 7, "relationship": True},
        "specialist_calls": [],
    }
    result = multi_agent._structured_data_specialist(_FakeSession(), state)

    assert calls == [("admin", "candidate", 7)]
    assert result["specialist_calls"][0]["result"] == {"related": ["candidate 9"]}


def test_ranking_specialist_passes_fixed_role_and_args(monkeypatch):
    calls = []

    def fake_rank(session, role, entity_type, required_skills, min_years_experience=None, top_k=5):
        calls.append((role, entity_type, required_skills, min_years_experience, top_k))
        return {"entity_type": entity_type, "matched_skill_names": required_skills, "ranked": []}

    monkeypatch.setattr(multi_agent.tools, "rank_by_criteria", fake_rank)

    state = {
        "role": "employer",
        "next_arguments": {"entity_type": "candidate", "required_skills": ["Python", "AWS"]},
        "specialist_calls": [],
    }
    result = multi_agent._ranking_specialist(_FakeSession(), state)

    assert calls == [("employer", "candidate", ["Python", "AWS"], None, 5)]
    assert result["specialist_calls"][0]["result"]["matched_skill_names"] == ["Python", "AWS"]


def test_run_multi_agent_turn_routes_to_retrieval_then_finishes(monkeypatch):
    fake_session = _patch_session(monkeypatch)
    monkeypatch.setattr(
        multi_agent.tools, "search_knowledge_base",
        lambda session, role, query, top_k=5: [
            RetrievedChunk(chunk_id=1, text="x", source_type="skill", source_entity_id=1, tags=[],
                            is_fresh=True),
        ],
    )
    generate_fn = _scripted_generate_fn([
        json.dumps({"next": "retrieval_specialist", "arguments": {"query": "python"}}),
        json.dumps({"next": "finish", "arguments": {}}),
    ])

    result = multi_agent.run_multi_agent_turn("employer", "what skills exist?", generate_fn=generate_fn)

    assert result["hops"] == 2
    assert len(result["specialist_calls"]) == 1
    assert result["specialist_calls"][0]["specialist"] == multi_agent.SPECIALIST_RETRIEVAL
    assert result["answer"] == "synthesized answer"
    assert fake_session.closed is True


def test_run_multi_agent_turn_stops_at_max_hops(monkeypatch):
    _patch_session(monkeypatch)
    calls = []
    monkeypatch.setattr(
        multi_agent.tools, "search_knowledge_base",
        lambda session, role, query, top_k=5: calls.append(query) or [],
    )
    # Always asks to call retrieval_specialist again, never "finish" -- the
    # hop cap, not the supervisor's own judgement, must end the loop.
    generate_fn = _scripted_generate_fn([
        json.dumps({"next": "retrieval_specialist", "arguments": {"query": f"q{i}"}}) for i in range(10)
    ])

    result = multi_agent.run_multi_agent_turn(
        "employer", "question", generate_fn=generate_fn, max_hops=3,
    )

    assert result["hops"] == 3
    assert len(calls) == 2  # specialist runs for hops 1 and 2; hop 3 goes straight to synthesis
    assert len(result["specialist_calls"]) == 2


def test_run_multi_agent_turn_malformed_supervisor_response_falls_back_to_finish(monkeypatch):
    _patch_session(monkeypatch)
    generate_fn = _scripted_generate_fn(["not valid json"])

    result = multi_agent.run_multi_agent_turn("employer", "question", generate_fn=generate_fn)

    assert result["hops"] == 1
    assert result["specialist_calls"] == []
    assert result["answer"] == "synthesized answer"
