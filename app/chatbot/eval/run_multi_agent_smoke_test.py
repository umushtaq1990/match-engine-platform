"""Live, standalone verification for app/chatbot/multi_agent.py -- calls
`run_multi_agent_turn` directly (no subprocess, no network transport: this
isn't a second server like `mcp_server.py`, just a second in-process
orchestration demo) against the real, live Postgres/Neo4j/Ollama stack, and
prints the full supervisor<->specialist routing trace plus the final
synthesized answer for a few representative questions, plus (with
`--memory`) the real checkpointer/store memory-layer proofs described in the
module's own docstring.

Does not touch `app.chatbot.graph`/`tools`/`retrieval`/`mcp_server`/the live
Streamlit chat page at all -- only imports `app.chatbot.multi_agent`.

**MLflow note**: unlike `run_mcp_smoke_test.py`, this script does NOT spawn a
subprocess, so there's no `env=` dict to pass `MLFLOW_TRACKING_URI` through
explicitly -- it just needs to already be set in this process's own
environment (same gotcha as before: `app.extraction.ollama_client.embed()`,
called transitively by the retrieval specialist, is `@mlflow.trace`-
decorated and hangs for hours instead of failing fast if `mlflow` isn't
reachable). `docker compose up -d mlflow` before running this, if the
retrieval specialist is exercised.

**Memory-layer note (`--memory`)**: constructs a real `PostgresSaver`/
`PostgresStore` against `DATABASE_URL` (the same connection string/service
every other table in this project already uses) and calls their own
`.setup()` once -- idempotent, additive, only creates their own internal
tables the first time, never touches any existing table.

**Driver-string gotcha, confirmed live**: `DATABASE_URL` is a SQLAlchemy
connection string (`postgresql+psycopg2://...`, this project's existing
driver, used everywhere else via `app.db`'s `create_engine`), but
`PostgresSaver`/`PostgresStore` are built on psycopg (v3), which doesn't
understand the `+psycopg2` dialect suffix -- it must be stripped before
passing the string to `.from_conn_string()`.

Run with: python -m app.chatbot.eval.run_multi_agent_smoke_test [--role ROLE]
  [--max-hops N] [--memory]
"""
import argparse
import json
import os

from app.chatbot.multi_agent import run_multi_agent_turn

_DEMO_QUESTIONS = [
    # Open-ended/descriptive -- should route to the retrieval specialist.
    "What skills do Python-focused candidates in this system typically have?",
    # Whole-pool, criteria-based -- should route to the ranking specialist.
    "Who are the top candidates with Python and AWS experience?",
    # One named id's own facts -- should route to the structured-data specialist.
    "What skills does candidate 1 have?",
]


def _print_trace(result: dict) -> None:
    for i, call in enumerate(result["specialist_calls"], start=1):
        print(f"  hop {i}: {call['specialist']}(arguments={call['arguments']!r})")
        print(f"    -> {json.dumps(call['result'], default=str)[:500]}")
    print(f"  hops used: {result['hops']}")
    if result["remembered_facts"]:
        print(f"  remembered_facts: {result['remembered_facts']}")
    print(f"  answer: {result['answer']}")


def _run_basic_demo(role: str, max_hops: int) -> None:
    for question in _DEMO_QUESTIONS:
        print(f"\n=== role={role!r} question={question!r} ===")
        result = run_multi_agent_turn(role, question, max_hops=max_hops)
        _print_trace(result)


def _run_memory_demo(role: str, max_hops: int) -> None:
    from langgraph.checkpoint.postgres import PostgresSaver
    from langgraph.store.postgres import PostgresStore

    database_url = os.environ["DATABASE_URL"].replace("postgresql+psycopg2://", "postgresql://")

    print("\n=== Short-term memory: checkpointer resumption on the same thread_id ===")
    with PostgresSaver.from_conn_string(database_url) as checkpointer:
        checkpointer.setup()
        result1 = run_multi_agent_turn(
            role, "What skills do Python-focused candidates typically have?", max_hops=max_hops,
            checkpointer=checkpointer, thread_id="smoke-test-thread",
        )
        print("-- turn 1 --")
        _print_trace(result1)

        result2 = run_multi_agent_turn(
            role, "And which of those also have AWS experience?", max_hops=max_hops,
            checkpointer=checkpointer, thread_id="smoke-test-thread",
        )
        print("-- turn 2, same thread_id -- specialist_calls below should include turn 1's hop too --")
        _print_trace(result2)

    print("\n=== Long-term memory: a fact remembered on one thread, recalled on a brand-new thread ===")
    with PostgresStore.from_conn_string(database_url) as store:
        store.setup()
        remember_result = run_multi_agent_turn(
            role, "Remember that I only want to see Python candidates from now on.", max_hops=max_hops,
            store=store, user_id="smoke-test-user", thread_id="smoke-test-thread-a",
        )
        print("-- remembering a fact, thread-a --")
        _print_trace(remember_result)

        recall_result = run_multi_agent_turn(
            role, "What candidates would you recommend?", max_hops=max_hops,
            store=store, user_id="smoke-test-user", thread_id="smoke-test-thread-b",
        )
        print("-- brand-new thread-b, same user_id -- remembered_facts below proves cross-thread recall --")
        _print_trace(recall_result)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", default="admin", help="role passed to run_multi_agent_turn")
    parser.add_argument("--max-hops", type=int, default=3)
    parser.add_argument(
        "--memory", action="store_true",
        help="also demonstrate the checkpointer/store memory layer against real Postgres",
    )
    args = parser.parse_args()

    _run_basic_demo(args.role, args.max_hops)
    if args.memory:
        _run_memory_demo(args.role, args.max_hops)
