# Demo config: `mcp_server.claude_desktop_config.example.json`

An example MCP client config entry for `app/chatbot/mcp_server.py`, suitable for pasting into
Claude Desktop's or Claude Code's own MCP config (e.g. `claude_desktop_config.json`'s top-level
`"mcpServers"` key, or Claude Code's `.mcp.json`). Not wired into any real config automatically --
copy the `"jme-chatbot-tools"` entry into your own config file and adjust the values below for
your environment (this example assumes the project's `docker-compose.yml` default ports, running
against `localhost`; adjust host/port/credentials if your stack differs).

Values, and why each one is there:

- `command`/`args`: runs `python -m app.chatbot.mcp_server` -- the server speaks MCP over stdio,
  so the client spawns it directly as a subprocess. Run from this repo's root (or set
  `"cwd"` in your client's config to this repo's absolute path) so `app.chatbot` resolves as a
  package.
- `DATABASE_URL`/`NEO4J_URI`/`NEO4J_PASSWORD`/`OLLAMA_URL`/`MLFLOW_TRACKING_URI`: the same
  connection settings `app/common/config.py`'s `Settings` reads everywhere else in this project --
  see that module for every field's meaning. All four backing services (`db`, `neo4j`, `ollama`,
  `mlflow`) must be reachable at these addresses before the server can answer a tool call --
  `docker compose up -d db neo4j ollama mlflow` from the repo root starts them with the matching
  default ports/credentials this example assumes.
- `MCP_SERVER_ROLE`: **the single most important value in this file** -- fixes which
  `app.chatbot.access_control` permission level this server instance runs as (`"employer"`,
  `"candidate"`, or `"admin"`). This is deliberately a server-launch-time setting, not something
  any MCP tool call can override -- see `app/chatbot/mcp_server.py`'s module docstring for why.
  `"employer"` (public-visibility data only) is the safe default used here; set it to `"admin"`
  only in a trusted local demo context, since that unlocks confidential candidate data.

Once wired in, restart your MCP client (Claude Desktop/Claude Code) and the four tools
(`search_knowledge_base`, `lookup_structured_data`, `lookup_graph_context`, `rank_by_criteria`)
should appear in its tool picker for that server.
