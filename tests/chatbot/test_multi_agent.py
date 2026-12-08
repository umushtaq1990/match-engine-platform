"""Unit tests for app.chatbot.multi_agent -- mocks app.chatbot.tools'
functions, app.chatbot.multi_agent.SessionLocal, and `generate_fn` (a
scripted fake drives the supervisor loop deterministically), so these run
with no live DB/Neo4j/LLM needed. The actual stdio/live-LLM run is exercised
by app/chatbot/eval/run_multi_agent_smoke_test.py instead -- same unit/
live-script split as test_mcp_server.py/run_mcp_smoke_test.py.
"""
import inspect
import json

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.store.memory import InMemoryStore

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
    to this graph -- it must never carry a role-shaped field, with or
    without memory enabled. See module docstring's Security section."""
    assert "role" not in json.dumps(multi_agent._supervisor_schema(enable_memory=False))
    assert "role" not in json.dumps(multi_agent._supervisor_schema(enable_memory=True))


def test_supervisor_schema_has_no_user_id_or_thread_id_field():
    """Same structural proof as the role test above, for the two new
    memory-layer identity parameters -- see module docstring's Security
    section: user_id/thread_id are trusted-caller parameters only, never
    something the supervisor's JSON output can set."""
    schema_text = json.dumps(multi_agent._supervisor_schema(enable_memory=True))
    assert "user_id" not in schema_text
    assert "thread_id" not in schema_text


def test_no_node_function_exposes_a_role_parameter():
    """role flows in only via run_multi_agent_turn's own parameter, supplied
    by the trusted caller -- no node function reads/sets it from LLM output."""
    for fn in (multi_agent._retrieval_specialist, multi_agent._structured_data_specialist,
               multi_agent._ranking_specialist, multi_agent._memory_specialist):
        params = inspect.signature(fn).parameters
        assert "role" not in params


def test_memory_specialist_has_no_user_id_param_settable_by_llm_output():
    """user_id is a plain argument the caller (_build_graph's closure) supplies
    directly -- never read from state["next_arguments"] (the LLM-controlled
    field). Structural proof mirroring the role tests above."""
    params = inspect.signature(multi_agent._memory_specialist).parameters
    assert list(params) == ["store", "user_id", "state"]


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


# --- Memory/context layer (step 3/3) ----------------------------------------
# Uses InMemorySaver/InMemoryStore -- zero new dependency, no live DB needed,
# the right choice for unit tests regardless of which backend the live demo
# (PostgresSaver/PostgresStore) uses. See module docstring's Memory/context
# layer section.

def test_recall_facts_returns_previously_stored_facts():
    store = InMemoryStore()
    store.put(("alice", "facts"), "f1", {"text": "prefers Python candidates"})
    store.put(("alice", "facts"), "f2", {"text": "based in Berlin"})
    store.put(("bob", "facts"), "f3", {"text": "a different user's fact"})

    facts = multi_agent.recall_facts(store, "alice")

    assert set(facts) == {"prefers Python candidates", "based in Berlin"}


def test_memory_specialist_writes_fact_under_the_given_user_id():
    store = InMemoryStore()
    state = {
        "next_arguments": {"fact": "only wants AWS candidates"}, "specialist_calls": [],
        "remembered_facts": [],
    }

    multi_agent._memory_specialist(store, "alice", state)

    assert multi_agent.recall_facts(store, "alice") == ["only wants AWS candidates"]
    assert multi_agent.recall_facts(store, "bob") == []
    assert state["specialist_calls"][0]["specialist"] == multi_agent.SPECIALIST_MEMORY


def test_run_multi_agent_turn_without_store_or_thread_id_is_unchanged(monkeypatch):
    """Regression guard for the 'opt-in, default-off' claim -- omitting every
    new memory-layer parameter must reproduce exactly today's one-shot,
    stateless behavior."""
    _patch_session(monkeypatch)
    generate_fn = _scripted_generate_fn([json.dumps({"next": "finish", "arguments": {}})])

    result = multi_agent.run_multi_agent_turn("employer", "question", generate_fn=generate_fn)

    assert result["remembered_facts"] == []
    assert result["specialist_calls"] == []


def test_run_multi_agent_turn_resumes_specialist_calls_on_same_thread_id(monkeypatch):
    _patch_session(monkeypatch)
    monkeypatch.setattr(
        multi_agent.tools, "search_knowledge_base",
        lambda session, role, query, top_k=5: [
            RetrievedChunk(chunk_id=1, text="x", source_type="skill", source_entity_id=1, tags=[],
                            is_fresh=True),
        ],
    )
    checkpointer = InMemorySaver()

    first_fn = _scripted_generate_fn([
        json.dumps({"next": "retrieval_specialist", "arguments": {"query": "python"}}),
        json.dumps({"next": "finish", "arguments": {}}),
    ])
    first = multi_agent.run_multi_agent_turn(
        "employer", "first question", generate_fn=first_fn, checkpointer=checkpointer, thread_id="t1",
    )
    assert len(first["specialist_calls"]) == 1

    # Second turn, same thread_id, supervisor finishes immediately -- any
    # specialist_calls present must be carried over from the checkpoint,
    # not reset to [].
    second_fn = _scripted_generate_fn([json.dumps({"next": "finish", "arguments": {}})])
    second = multi_agent.run_multi_agent_turn(
        "employer", "second question", generate_fn=second_fn, checkpointer=checkpointer, thread_id="t1",
    )
    assert len(second["specialist_calls"]) == 1  # carried over from turn 1, not reset
    assert second["specialist_calls"][0]["specialist"] == multi_agent.SPECIALIST_RETRIEVAL


def test_run_multi_agent_turn_different_thread_id_does_not_see_other_threads_state(monkeypatch):
    _patch_session(monkeypatch)
    monkeypatch.setattr(
        multi_agent.tools, "search_knowledge_base",
        lambda session, role, query, top_k=5: [],
    )
    checkpointer = InMemorySaver()

    fn_a = _scripted_generate_fn([
        json.dumps({"next": "retrieval_specialist", "arguments": {"query": "a"}}),
        json.dumps({"next": "finish", "arguments": {}}),
    ])
    multi_agent.run_multi_agent_turn(
        "employer", "question", generate_fn=fn_a, checkpointer=checkpointer, thread_id="thread-a",
    )

    fn_b = _scripted_generate_fn([json.dumps({"next": "finish", "arguments": {}})])
    result_b = multi_agent.run_multi_agent_turn(
        "employer", "question", generate_fn=fn_b, checkpointer=checkpointer, thread_id="thread-b",
    )

    assert result_b["specialist_calls"] == []


def test_run_multi_agent_turn_recalls_facts_across_separate_threads(monkeypatch):
    """The long-term-memory proof: a fact remembered on one thread must be
    visible on a completely different, brand-new thread for the same
    user_id -- this is the whole point of a cross-thread store, as opposed
    to the thread-scoped checkpointer tested above."""
    _patch_session(monkeypatch)
    store = InMemoryStore()

    remember_fn = _scripted_generate_fn([
        json.dumps({
            "next": "memory_specialist", "arguments": {"fact": "only wants Python candidates"},
        }),
        json.dumps({"next": "finish", "arguments": {}}),
    ])
    multi_agent.run_multi_agent_turn(
        "employer", "remember that I only want Python candidates", generate_fn=remember_fn,
        store=store, user_id="alice", thread_id="thread-1",
    )

    recall_fn = _scripted_generate_fn([json.dumps({"next": "finish", "arguments": {}})])
    result = multi_agent.run_multi_agent_turn(
        "employer", "a brand new conversation", generate_fn=recall_fn, store=store, user_id="alice",
        thread_id="thread-2",
    )

    assert result["remembered_facts"] == ["only wants Python candidates"]
