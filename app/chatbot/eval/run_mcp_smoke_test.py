"""Live, standalone verification for app/chatbot/mcp_server.py -- spawns the
real MCP server as a stdio subprocess (the same way a real MCP client like
Claude Desktop/Claude Code would) via the official `mcp` SDK's own `Client`/
`StdioServerParameters`, and calls all 4 tools against the real, live
Postgres/Neo4j/Ollama stack. Never imports `app.chatbot` internals directly
-- this script only ever talks to the already-running server subprocess
over MCP, same "don't touch the thing being verified" discipline as every
other live-verification script this project has.

Does not touch `app.chatbot.graph`/`tools`/`retrieval`/the live Streamlit
chat page at all.

**Env var gotcha, confirmed live**: `StdioServerParameters`'s spawned
subprocess does NOT inherit this process's full environment -- only a
minimal POSIX allow-list, plus whatever is explicitly passed via its own
`env=` dict. This script passes DATABASE_URL/NEO4J_URI/NEO4J_PASSWORD/
OLLAMA_URL/MCP_SERVER_ROLE/PATH explicitly for that reason.

**MLflow is required, even though this script never calls MLflow itself**:
`app.extraction.ollama_client.embed()` (called transitively by
`search_knowledge_base`) is `@mlflow.trace`-decorated, and
`MLFLOW_TRACKING_URI` is read from the environment globally by the `mlflow`
package the moment it's imported -- confirmed this exact failure mode
earlier this session (app.chatbot.eval.run_llamaindex_eval.py): with the
`mlflow` Docker service not running, that decorator's span-export path hangs
for HOURS with no error, rather than failing fast, because it's an async
background-queue flush, not a simple blocking HTTP call. `docker compose up
-d mlflow` must be running before this script, and MLFLOW_TRACKING_URI is
passed through in the subprocess's `env=` dict below for that reason.

Run with: python -m app.chatbot.eval.run_mcp_smoke_test [--role ROLE]
  [--candidate-id N] [--job-id N] [--skill-name NAME] [--query TEXT]
"""
import argparse
import asyncio
import json
import os
import sys

from mcp import Client, StdioServerParameters

_REQUIRED_ENV_VARS = (
    "DATABASE_URL", "NEO4J_URI", "NEO4J_PASSWORD", "OLLAMA_URL", "MLFLOW_TRACKING_URI",
)


def _server_env(role: str) -> dict[str, str]:
    """Builds the spawned server's environment explicitly -- see module
    docstring on why this can't just be inherited."""
    env = {name: os.environ[name] for name in _REQUIRED_ENV_VARS if name in os.environ}
    env["MCP_SERVER_ROLE"] = role
    # The child needs PATH to find the `python` interpreter itself, and
    # (on Windows) SYSTEMROOT for basic OS-level resolution -- the SDK docs
    # only document a POSIX allow-list, so these are passed defensively
    # rather than assumed.
    if "PATH" in os.environ:
        env["PATH"] = os.environ["PATH"]
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return env


async def _call(client: Client, name: str, arguments: dict) -> object:
    """None of the 4 wrapped tools declare `structured_output` (their plain
    `dict`/`list[dict]` return types aren't structured-output-serializable
    -- confirmed live, the SDK raises `InvalidSignature` if forced), so the
    real payload comes back as a JSON string in the first text content
    block, not `result.structured_content` (which stays `None` here)."""
    result = await client.call_tool(name, arguments)
    return json.loads(result.content[0].text)


async def run_smoke_test(
    role: str, candidate_id: int, job_id: int, skill_name: str, query: str,
) -> None:
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "app.chatbot.mcp_server"], env=_server_env(role),
    )
    async with Client(server) as client:
        tools = await client.list_tools()
        print(f"list_tools() -> {[t.name for t in tools.tools]}")
        for t in tools.tools:
            assert t.description, f"tool {t.name} has no description"

        print(f"\n--- search_knowledge_base(query={query!r}) ---")
        print(await _call(client, "search_knowledge_base", {"query": query, "top_k": 3}))

        print(f"\n--- lookup_structured_data(entity_type=candidate, entity_id={candidate_id}) "
              f"[role={role}] ---")
        print(await _call(
            client, "lookup_structured_data", {"entity_type": "candidate", "entity_id": candidate_id},
        ))

        print(f"\n--- lookup_structured_data(entity_type=job, entity_id={job_id}) ---")
        print(await _call(client, "lookup_structured_data", {"entity_type": "job", "entity_id": job_id}))

        print(f"\n--- lookup_graph_context(entity_type=job, entity_id={job_id}) ---")
        print(await _call(client, "lookup_graph_context", {"entity_type": "job", "entity_id": job_id}))

        print(f"\n--- rank_by_criteria(entity_type=candidate, required_skills=[{skill_name!r}]) ---")
        print(await _call(
            client, "rank_by_criteria",
            {"entity_type": "candidate", "required_skills": [skill_name], "top_k": 3},
        ))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--role", default="admin", help="MCP_SERVER_ROLE to launch the server with")
    parser.add_argument("--candidate-id", type=int, default=1)
    parser.add_argument("--job-id", type=int, default=1)
    parser.add_argument("--skill-name", default="Python")
    parser.add_argument("--query", default="candidates with Python experience")
    args = parser.parse_args()

    asyncio.run(run_smoke_test(args.role, args.candidate_id, args.job_id, args.skill_name, args.query))
