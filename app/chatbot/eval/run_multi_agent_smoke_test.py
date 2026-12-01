"""Live, standalone verification for app/chatbot/multi_agent.py -- calls
`run_multi_agent_turn` directly (no subprocess, no network transport: this
isn't a second server like `mcp_server.py`, just a second in-process
orchestration demo) against the real, live Postgres/Neo4j/Ollama stack, and
prints the full supervisor<->specialist routing trace plus the final
synthesized answer for a few representative questions.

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

Run with: python -m app.chatbot.eval.run_multi_agent_smoke_test [--role ROLE]
  [--max-hops N]
"""
import argparse
import json

from app.chatbot.multi_agent import run_multi_agent_turn

_DEMO_QUESTIONS = [
    # Open-ended/descriptive -- should route to the retrieval specialist.
    "What skills do Python-focused candidates in this system typically have?",
    # Whole-pool, criteria-based -- should route to the ranking specialist.
    "Who are the top candidates with Python and AWS experience?",
    # One named id's own facts -- should route to the structured-data specialist.
    "What skills does candidate 1 have?",
]


def _print_trace(role: str, question: str, max_hops: int) -> None:
    print(f"\n=== role={role!r} question={question!r} ===")
    result = run_multi_agent_turn(role, question, max_hops=max_hops)
    for i, call in enumerate(result["specialist_calls"], start=1):
        print(f"  hop {i}: {call['specialist']}(arguments={call['arguments']!r})")
        print(f"    -> {json.dumps(call['result'], default=str)[:500]}")
    print(f"  hops used: {result['hops']}")
    print(f"  answer: {result['answer']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", default="admin", help="role passed to run_multi_agent_turn")
    parser.add_argument("--max-hops", type=int, default=3)
    args = parser.parse_args()

    for question in _DEMO_QUESTIONS:
        _print_trace(args.role, question, args.max_hops)
