"""A decoupled multi-agent orchestration demo: a supervisor node routes each
hop to one of three specialist sub-agents, each a thin wrapper around this
project's existing, already-tested `app.chatbot.tools` functions, looping
until the supervisor decides to finish (or a hop cap is hit), then a
synthesis node composes the final answer from whatever the specialists
gathered.

Second of three planned agentic-AI capability additions for this project
(MCP tool server -> **multi-agent orchestration** -> memory/context layer --
see docs/architecture/application-services/rag-chatbot.md's Roadmap).
Deliberately NOT imported by `app.chatbot.graph`/`app.chatbot.mcp_server`/
the live Streamlit chat page, and does not alter any of them -- a second,
additive demonstration of agentic orchestration over the same four
already-fail-closed tool functions, not a replacement for the live single-
pass agent in `graph.py`. Zero new business logic: every specialist node
below is a thin adapter (open a session, call the existing pure function,
serialize its return value, close the session) -- identical discipline to
`app.chatbot.mcp_server`'s wrappers.

**Supervisor pattern, the standard LangGraph multi-agent architecture**: a
`supervisor` node repeatedly asks the LLM which specialist to delegate to
next (or to finish), via the same JSON-schema `response_format` prompting
trick `graph.py`'s `_decide_tools` already uses -- the local qwen2.5 model
has no native function-calling API. `add_conditional_edges` routes from the
supervisor to the chosen specialist node, which runs and returns control to
the supervisor, looping until it says "finish" or `max_hops` is reached (a
hard fail-safe cap, same discipline as `graph.py`'s 2-tool-call cap --
prevents an infinite loop on a confused small model). A `synthesize_answer`
node then composes the final answer from every specialist result gathered
along the way.

**Security property, carried over unchanged from `graph.py`/`mcp_server.py`**:
`role` is a plain parameter of `run_multi_agent_turn`, supplied by whatever
trusted code calls it -- never a field the supervisor's JSON output can set,
never something a specialist node reads from LLM-generated text. The threat
model here matches `graph.py`'s own (one trusted process, an authenticated
role passed in by the caller), not `mcp_server.py`'s stricter one (an
external MCP client's LLM choosing arguments) -- so no server-side-fixed
config constant is needed here, just the same "never an LLM-settable field"
discipline.

Run the live demo: `python -m app.chatbot.eval.run_multi_agent_smoke_test`.
"""
import json
from typing import TypedDict

from langgraph.graph import END, StateGraph
from sqlalchemy.orm import Session

from app.chatbot import tools
from app.chatbot.llm_backend import GenerateFn
from app.chatbot.llm_backend import resolve_generate_fn as _resolve_generate_fn
from app.db import SessionLocal

_LLM_MODEL = "qwen2.5:3b"

SPECIALIST_RETRIEVAL = "retrieval_specialist"
SPECIALIST_STRUCTURED_DATA = "structured_data_specialist"
SPECIALIST_RANKING = "ranking_specialist"
FINISH = "finish"
SYNTHESIZE = "synthesize_answer"

_SPECIALIST_DESCRIPTIONS = {
    SPECIALIST_RETRIEVAL: tools.TOOL_SPECS[0]["description"],
    SPECIALIST_STRUCTURED_DATA: (
        f"{tools.TOOL_SPECS[1]['description']} Also handles relationship/similarity questions about "
        f"one named candidate/job ({tools.GRAPH_TOOL_SPEC['description']})"
    ),
    SPECIALIST_RANKING: tools.RANK_TOOL_SPEC["description"],
}

_SUPERVISOR_PROMPT = """You are a supervisor coordinating specialist sub-agents to answer a question \
about this platform's internal talent database (candidates, jobs, skills, courses).

Specialists available:
- {retrieval}: {retrieval_desc}
- {structured_data}: {structured_data_desc}
- {ranking}: {ranking_desc}

Specialist results so far:
{results}

Conversation so far:
{history}

User's question: {question}

Decide which specialist to call next, and with what arguments, or "finish" if the specialists above \
already gathered enough to answer (or no specialist can help at all). Output JSON: \
{{"next": "{retrieval}" | "{structured_data}" | "{ranking}" | "finish", "arguments": {{...}}}}. \
For {retrieval}, arguments is {{"query": "..."}}. For {structured_data}, arguments is \
{{"entity_type": "candidate"|"job"|"skill"|"course", "entity_id": int (candidate/job), "entity_name": \
str (skill/course)}} -- or, for a similarity/relationship question about one named candidate/job, \
{{"entity_type": "candidate"|"job", "entity_id": int, "relationship": true}}. For {ranking}, arguments \
is {{"entity_type": "candidate"|"job", "required_skills": [...], "min_years_experience": int \
(optional)}}. Call at most {max_hops} specialists total; do not repeat a specialist with the same \
arguments twice.
"""

_SYNTHESIZE_PROMPT = """You are the recruiting assistant for this platform's internal talent database.

Using ONLY the information below, answer the user's question. Do not invent any detail not present \
here. If the information doesn't answer the question, say so plainly rather than guessing.

Information gathered by specialists:
{results}

Conversation so far:
{history}

User's question: {question}

Answer in 2-4 plain sentences.
"""

_SUPERVISOR_SCHEMA = {
    "type": "object",
    "properties": {
        "next": {
            "type": "string",
            "enum": [SPECIALIST_RETRIEVAL, SPECIALIST_STRUCTURED_DATA, SPECIALIST_RANKING, FINISH],
        },
        "arguments": {"type": "object"},
    },
    "required": ["next", "arguments"],
}


class MultiAgentState(TypedDict):
    question: str
    role: str
    history_text: str
    hops: int
    max_hops: int
    next_specialist: str
    next_arguments: dict
    specialist_calls: list[dict]
    answer: str


def _supervise(generate_fn: GenerateFn, model: str, state: MultiAgentState) -> MultiAgentState:
    results_text = json.dumps(state["specialist_calls"], indent=2, default=str) if state[
        "specialist_calls"
    ] else "(none yet)"
    prompt = _SUPERVISOR_PROMPT.format(
        retrieval=SPECIALIST_RETRIEVAL, retrieval_desc=_SPECIALIST_DESCRIPTIONS[SPECIALIST_RETRIEVAL],
        structured_data=SPECIALIST_STRUCTURED_DATA,
        structured_data_desc=_SPECIALIST_DESCRIPTIONS[SPECIALIST_STRUCTURED_DATA],
        ranking=SPECIALIST_RANKING, ranking_desc=_SPECIALIST_DESCRIPTIONS[SPECIALIST_RANKING],
        results=results_text, history=state["history_text"] or "(none yet)", question=state["question"],
        max_hops=state["max_hops"],
    )
    raw = generate_fn(model, prompt, response_format=_SUPERVISOR_SCHEMA)
    try:
        decision = json.loads(raw)
    except json.JSONDecodeError:
        decision = {}
    if not isinstance(decision, dict) or decision.get("next") not in (
        SPECIALIST_RETRIEVAL, SPECIALIST_STRUCTURED_DATA, SPECIALIST_RANKING, FINISH,
    ):
        # Fail-safe, not fail-open: an unparseable/malformed supervisor
        # response finishes the loop (falls through to synthesis with
        # whatever's gathered so far) rather than erroring or retrying
        # forever -- same discipline as graph.py's _decide_tools falling
        # back to [] on a bad response.
        decision = {"next": FINISH, "arguments": {}}
    state["next_specialist"] = decision["next"]
    state["next_arguments"] = decision.get("arguments") or {}
    state["hops"] += 1
    return state


def _route_from_supervisor(state: MultiAgentState) -> str:
    if state["hops"] >= state["max_hops"] or state["next_specialist"] == FINISH:
        return SYNTHESIZE
    return state["next_specialist"]


def _retrieval_specialist(session: Session, state: MultiAgentState) -> MultiAgentState:
    args = state["next_arguments"]
    query = args.get("query") or state["question"]
    chunks = tools.search_knowledge_base(session, state["role"], query)
    result = [{"chunk_id": c.chunk_id, "text": c.text, "source_type": c.source_type} for c in chunks]
    state["specialist_calls"].append({
        "specialist": SPECIALIST_RETRIEVAL, "arguments": {"query": query}, "result": result,
    })
    return state


def _structured_data_specialist(session: Session, state: MultiAgentState) -> MultiAgentState:
    args = state["next_arguments"]
    entity_type = str(args.get("entity_type") or "")
    entity_id = args.get("entity_id")
    entity_id = int(entity_id) if entity_id is not None else None
    entity_name = args.get("entity_name")
    entity_name = str(entity_name) if entity_name is not None else None

    if args.get("relationship") and entity_id is not None:
        result = tools.lookup_graph_context(session, state["role"], entity_type, entity_id)
    else:
        result = tools.lookup_structured_data(session, state["role"], entity_type, entity_id, entity_name)

    state["specialist_calls"].append({
        "specialist": SPECIALIST_STRUCTURED_DATA, "arguments": args, "result": result,
    })
    return state


def _ranking_specialist(session: Session, state: MultiAgentState) -> MultiAgentState:
    args = state["next_arguments"]
    entity_type = str(args.get("entity_type") or "")
    required_skills = [str(s) for s in (args.get("required_skills") or [])]
    min_years = args.get("min_years_experience")
    min_years = int(min_years) if min_years is not None else None
    top_k = int(args["top_k"]) if args.get("top_k") is not None else 5

    result = tools.rank_by_criteria(
        session, state["role"], entity_type, required_skills,
        min_years_experience=min_years, top_k=top_k,
    )
    state["specialist_calls"].append({
        "specialist": SPECIALIST_RANKING, "arguments": args, "result": result,
    })
    return state


def _synthesize_answer(generate_fn: GenerateFn, model: str, state: MultiAgentState) -> MultiAgentState:
    results_text = json.dumps(state["specialist_calls"], indent=2, default=str) if state[
        "specialist_calls"
    ] else "(no information gathered)"
    prompt = _SYNTHESIZE_PROMPT.format(
        results=results_text, history=state["history_text"] or "(none yet)", question=state["question"],
    )
    state["answer"] = generate_fn(model, prompt, max_tokens=400).strip()
    return state


def _build_graph(session: Session, generate_fn: GenerateFn, model: str = _LLM_MODEL):
    workflow = StateGraph(MultiAgentState)
    workflow.add_node("supervisor", lambda state: _supervise(generate_fn, model, state))
    workflow.add_node(SPECIALIST_RETRIEVAL, lambda state: _retrieval_specialist(session, state))
    workflow.add_node(SPECIALIST_STRUCTURED_DATA, lambda state: _structured_data_specialist(session, state))
    workflow.add_node(SPECIALIST_RANKING, lambda state: _ranking_specialist(session, state))
    workflow.add_node(SYNTHESIZE, lambda state: _synthesize_answer(generate_fn, model, state))

    workflow.set_entry_point("supervisor")
    workflow.add_conditional_edges("supervisor", _route_from_supervisor, {
        SPECIALIST_RETRIEVAL: SPECIALIST_RETRIEVAL,
        SPECIALIST_STRUCTURED_DATA: SPECIALIST_STRUCTURED_DATA,
        SPECIALIST_RANKING: SPECIALIST_RANKING,
        SYNTHESIZE: SYNTHESIZE,
    })
    workflow.add_edge(SPECIALIST_RETRIEVAL, "supervisor")
    workflow.add_edge(SPECIALIST_STRUCTURED_DATA, "supervisor")
    workflow.add_edge(SPECIALIST_RANKING, "supervisor")
    workflow.add_edge(SYNTHESIZE, END)
    return workflow.compile()


def run_multi_agent_turn(
    role: str, question: str, history_text: str = "", generate_fn: GenerateFn | None = None,
    model: str = _LLM_MODEL, max_hops: int = 3,
) -> dict:
    """Builds and invokes the supervisor/specialist graph once for one
    question. Opens its own `SessionLocal()` session for the duration of
    the run (the specialist nodes all need one; one session per turn,
    matching `graph.py`'s own per-turn-session lifetime), closed on exit
    regardless of outcome.

    Args:
        role: gates confidential data exactly like `graph.py`'s `run_chat_turn`
            -- a plain parameter supplied by the (trusted) caller, never an
            LLM-settable field. See module docstring's Security section.
        question: the user's question.
        history_text: prior conversation turns, if any (same shape as
            `graph.py`'s `_format_history` output) -- optional, this demo is
            typically run single-turn.
        generate_fn: which LLM client's `generate()` to call -- defaults to
            Ollama, same as `graph.py`.
        model: the Ollama model name -- defaults to `_LLM_MODEL`
            (`qwen2.5:3b`), same as the live chat page's choice.
        max_hops: hard cap on supervisor<->specialist round trips (fail-safe
            against an infinite loop on a confused small model).

    Returns:
        dict: `{"answer": str, "specialist_calls": list[dict] (the full
            routing trace -- which specialist was called, with what
            arguments, and what it returned, in order), "hops": int}`.
    """
    if generate_fn is None:
        generate_fn = _resolve_generate_fn("ollama")
    session = SessionLocal()
    try:
        graph = _build_graph(session, generate_fn, model=model)
        initial_state: MultiAgentState = {
            "question": question, "role": role, "history_text": history_text, "hops": 0,
            "max_hops": max_hops, "next_specialist": "", "next_arguments": {}, "specialist_calls": [],
            "answer": "",
        }
        final_state = graph.invoke(initial_state)
    finally:
        session.close()
    return {
        "answer": final_state["answer"], "specialist_calls": final_state["specialist_calls"],
        "hops": final_state["hops"],
    }
