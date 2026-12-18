# Codex CLI: what an ntk adapter and a huddle seat would need

Status: research note, December 2026. `scripts/ntk_pkg/adapters/codex.py` holds the `codex:` id prefix, but it enforces nothing. On the huddle's trust ladder Codex starts `off`, capped at `public`.

## How Codex configures MCP servers (from OpenAI's Codex docs)

- Servers are defined as `[mcp_servers.<name>]` tables (`command`, `args`, `env`, or a URL for HTTP servers) in `~/.codex/config.toml`. `codex mcp` manages them from the command line.
- A project can carry its own `.codex/config.toml`. Codex loads project layers **only when the user has marked the project trusted**. In an untrusted project, user and system config still load, but project `.codex/` files (config, hooks, rules) are ignored.
- Codex walks from the project root to the working folder and loads every `.codex/config.toml` it finds. The file closest to the working folder wins for a key.
- Project config can't override provider, auth, notification or telemetry keys.

Sources: [Model Context Protocol (Codex docs)](https://developers.openai.com/codex/mcp), [Config basics](https://developers.openai.com/codex/config-basic), [Configuration reference](https://developers.openai.com/codex/config-reference), [Advanced configuration](https://developers.openai.com/codex/config-advanced).

## What an adapter would do

1. **Read:**
   - the user-level `[mcp_servers]` from `~/.codex/config.toml` (or `$CODEX_HOME`);
   - each project's `.codex/config.toml`;
   - which projects are trusted.

   Server names only, never values (they can hold tokens), as the Antigravity adapter already does with `mcp_config.json`.
2. **Ids:** `codex:mcp:<server>`.
3. **Scope per folder:** write per-server overrides that turn a server off (the exact key needs checking against the installed version) into the project's `.codex/config.toml`, after a backup. Keep every other key, and record what ntk wrote in an owned-file, as the context-window and Antigravity code do.
   - **Catch:** in an untrusted project Codex ignores the file, so a deny would silently do nothing. The adapter must report such folders as uncontrolled (`connectors_off` → None), not as clean.
4. **TOML:** the standard library reads TOML (`tomllib`, Python 3.11+) but can't write it. Writing needs a small, careful writer for the one table ntk owns, and no third-party dependency.

## What a huddle seat would need

Measure, as `docs/huddle-identity.md` did for Claude Code:

- the cwd a stdio server gets;
- the parent process name;
- any environment variable naming the session or project.

Until then Codex can only take part through a Claude session posting its results `via=codex`, and only after you move it from `off` to `via-hub`.

## Not measured here

Codex is not installed on the machine this note was written on.
