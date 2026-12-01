"""A decoupled MCP (Model Context Protocol) server exposing this project's
existing, already-tested chatbot tool functions (`app.chatbot.tools`) to any
MCP-aware client (Claude Desktop, Claude Code, a custom MCP client) over the
standard stdio transport.

Deliberately NOT imported by `app.chatbot.graph`/the live Streamlit chat
page, and does not alter either -- a second, additive entry point onto the
same four already-fail-closed tool functions, not a change to how the
existing LangGraph agent calls them. Zero new business logic: each
`@mcp.tool()` wrapper below is a thin adapter (open a session, call the
existing pure function, serialize its return value, close the session).

**Security property, the most important thing about this module**: `role`
(which gates confidential candidate data -- see
`app.chatbot.access_control.allowed_visibilities`) is fixed server-side via
`settings.mcp_server_role`, read once into the `_ROLE` module constant below,
and is NOT an argument on any `@mcp.tool()`-decorated function. An MCP
client's LLM chooses tool *call arguments* from conversation context --
including content it has retrieved, which may be attacker-controlled -- so
if `role` were a parameter, a prompt-injection payload could simply ask for
`role="admin"` and defeat `access_control`'s fail-closed design outright.
Because the wrapper functions below have no `role` parameter at all, this
isn't just discouraged by convention: the MCP tool schema the SDK generates
from each function's signature (confirmed live) structurally cannot carry a
`role` field, so a connected LLM has no slot to put one in. Changing which
role this server runs as is an operator decision made before the process
starts (the `MCP_SERVER_ROLE` env var in whatever launches this process),
never a request-time one.

**API note for future readers**: the official MCP Python SDK (`mcp` on
PyPI) renamed its `FastMCP` server class to `MCPServer` in its v2 line --
confirmed live against the current release (2.3.0) and the SDK's own
docs/README, since most existing examples/tutorials (and most LLM training
data) still show the old `from mcp.server.fastmcp import FastMCP` name,
which now raises `ModuleNotFoundError`. The `@mcp.tool()` decorator itself
is unchanged.

**Dependency note**: `mcp==2.3.0` is intentionally NOT in
`app/requirements-dev.txt` -- it force-upgrades `starlette` (via its
`sse-starlette>=3.0.0` dependency, which hard-requires `starlette>=0.49.1`)
to a version incompatible with `requirements-api.txt`'s pinned
`fastapi==0.115.0`/`prometheus-fastapi-instrumentator==7.0.0`. Confirmed
destructively during implementation: installing it into the shared dev venv
broke `fastapi` routing (`tests/analytics/test_auth.py` failed to even
collect) immediately, reverted right away. It lives only in
`app/requirements-golden-drilldown.txt`, which doesn't pull in `fastapi`
anywhere -- this module is only ever imported inside that container, or
inside an isolated venv dedicated to this module, never the shared dev venv.

Run directly: `python -m app.chatbot.mcp_server` (speaks MCP over stdio).
"""
import dataclasses

from mcp.server import MCPServer

from app.chatbot import tools
from app.common.config import settings
from app.db import SessionLocal

mcp = MCPServer("jme-chatbot-tools")

# Fixed at import time, from server-side config only -- see module docstring.
_ROLE = settings.mcp_server_role


@mcp.tool(description=tools.TOOL_SPECS[0]["description"])
def search_knowledge_base(query: str, top_k: int = 5) -> list[dict]:
    """Semantic search over the knowledge base -- wraps
    `app.chatbot.tools.search_knowledge_base` unmodified, fixed `role`.
    """
    session = SessionLocal()
    try:
        chunks = tools.search_knowledge_base(session, _ROLE, query, top_k=top_k)
        return [dataclasses.asdict(chunk) for chunk in chunks]
    finally:
        session.close()


@mcp.tool(description=tools.TOOL_SPECS[1]["description"])
def lookup_structured_data(
    entity_type: str, entity_id: int | None = None, entity_name: str | None = None,
) -> dict:
    """Exact structured lookup for one candidate/job/skill/course -- wraps
    `app.chatbot.tools.lookup_structured_data` unmodified, fixed `role`.
    """
    session = SessionLocal()
    try:
        return tools.lookup_structured_data(session, _ROLE, entity_type, entity_id, entity_name)
    finally:
        session.close()


@mcp.tool(description=tools.GRAPH_TOOL_SPEC["description"])
def lookup_graph_context(entity_type: str, entity_id: int | None = None) -> dict:
    """Knowledge-graph relationship lookup for one candidate/job -- wraps
    `app.chatbot.tools.lookup_graph_context` unmodified, fixed `role`.
    """
    session = SessionLocal()
    try:
        return tools.lookup_graph_context(session, _ROLE, entity_type, entity_id)
    finally:
        session.close()


@mcp.tool(description=tools.RANK_TOOL_SPEC["description"])
def rank_by_criteria(
    entity_type: str, required_skills: list[str],
    min_years_experience: int | None = None, top_k: int = 5,
) -> dict:
    """Ranks all candidates/jobs by skill-match criteria -- wraps
    `app.chatbot.tools.rank_by_criteria` unmodified, fixed `role`.
    """
    session = SessionLocal()
    try:
        return tools.rank_by_criteria(
            session, _ROLE, entity_type, required_skills,
            min_years_experience=min_years_experience, top_k=top_k,
        )
    finally:
        session.close()


if __name__ == "__main__":
    mcp.run(transport="stdio")
