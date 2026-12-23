# Huddle: how the MCP server knows who is calling

The huddle server is a stdio MCP server, and it decides who is calling from the context it was **launched** in. It never takes identity from a tool argument. This file records what each host gives a server at launch, measured with a throwaway probe server, and the rules that follow.

## Claude Code (measured with 2.1.352)

| Signal | Interactive (`claude`) | Headless (`claude -p`) | Trust |
|---|---|---|---|
| Process cwd | the folder the session started in (a subfolder stays a subfolder; it is not moved to the git root) | same | primary |
| `CLAUDE_PROJECT_DIR` | same as cwd | same as cwd | must equal cwd |
| `CLAUDE_CODE_SESSION_ID` | one uuid per session | one uuid per session | used as the session id |
| `CLAUDE_CODE_ENTRYPOINT` | `cli` | `sdk-cli` | gives `session_kind`: interactive or headless |
| Parent process | the `claude` binary | the `claude` binary | must be `claude` |
| `initialize` → `clientInfo.name` | `claude-code` | `claude-code` | informational only |
| `additionalDirectories` / `--add-dir` | not passed to the server | not passed to the server | read from `.claude/settings.json`; `--add-dir` from the parent's argv |

Each tool call's `_meta` carries `claudecode/toolUseId`, which the audit log can record for each call.

## Spoofing

A process started from a shell can set any environment variable and send any `clientInfo`. In the probe, `CLAUDE_PROJECT_DIR=/…/fake CLAUDE_CODE_SESSION_ID=spoofed python3 server.py` was accepted as written. It still left two signs:

- its cwd did not match `CLAUDE_PROJECT_DIR`;
- its parent was `/bin/zsh`, not `claude`.

**The rules the server uses:**
1. The folder is the realpath of the cwd. If `CLAUDE_PROJECT_DIR` is set and differs from it, the server refuses to start.
2. The parent process must be the host's binary (`claude` for `claude-code`). Otherwise the server runs with no rooms and logs the refusal.
3. The platform comes from `NTK_HUDDLE_PLATFORM`, which ntk writes into the registration, and it must match the parent binary.
4. Tool arguments never carry identity.

**What this does not stop.** Every agent runs as the same OS user. An agent with a shell could:

- `cd` into another folder and start a real `claude -p` there, which would legitimately get that folder's rooms;
- read the huddle files under `data_dir` directly.

The huddle's boundary against a determined local agent is therefore the same as the filesystem's: Claude Code's own permission rules and sandbox, and what auto mode refuses. It does not add a new one. Its job is to make honest coordination easy, keep need-to-know scoping on by default, and leave an audit trail where tampering shows. It is not a sandbox, and the README says so.

**Not covered:** a directory added during a session with `/add-dir` is invisible to the server, so the session tier can be too low until the session restarts. The SessionStart line and the docs tell agents to restart a session after `/add-dir` in a huddle project.

## Antigravity (`agy`)

Measured with the `agy` CLI (1.5.30) in print mode. A throwaway probe server was registered with `agy mcp add` and removed straight afterwards.

| What the server sees | `agy -p` from a subfolder | `agy -p --add-dir <dir>` |
|---|---|---|
| Server started | at session start, before any tool call | same |
| cwd | the launch folder, even a subfolder | the launch folder |
| Parent process | `agy`, with its full argv readable | same, and `--add-dir <dir>` shows in the argv |
| Antigravity-specific env vars | none | none |

Two results matter for the huddle.

**Platform and session identity:**
- Nothing in the environment says "Antigravity" or names the session. The environment is inherited from whatever started `agy`. Started from a Claude Code session, the probe saw that session's `CLAUDE_CODE_*` variables.
- So the platform has to come from the registration's own `NTK_HUDDLE_PLATFORM` plus a parent process named `agy`, never from inherited variables. The folder comes from the cwd. The extra folders come from the parent's argv, the same as Claude Code.

**Tool permissions:**
- In headless mode, `agy` refuses MCP tool calls unless an allow rule exists (`mcp(<server>/…)` in its settings).
- A direct seat would need ntk to write that rule only for the huddle server, in the projects that have rooms.

Not measured:
- project-level MCP settings, since `agy` registers servers only in its global config.

The `agy` CLI has no seat: a server it starts is refused. It was measured on 1.5.30, and 1.6.0 added a shared-server mode (`--server`, `--no-server`) that may change the result.

## Antigravity desktop app

Observed on 2026-12-21 by looking at the servers a running app had already started. No probe was registered.

| What the server sees | Desktop app |
|---|---|
| Server started | once, when the app starts, for all projects and conversations |
| cwd | `/`, unless the server's own command changes it |
| Parent process | `language_server`, inside `Antigravity.app` |
| Config | `~/.gemini/config/mcp_config.json` (`~/.gemini/antigravity/mcp_config.json` is a link to it) |

So the launch says nothing about which folder is asking, and the cwd rule can't work. ntk uses **seats** instead:

1. **One server per folder.** ntk registers `ntk-huddle-<folder>-<hash>` in the global config, with the folder in `NTK_HUDDLE_FOLDER`. The variable is honored only for `antigravity`, and only under a `language_server` parent. Inherited `CLAUDE_*` variables are ignored.
2. **One Antigravity project per seat.** ntk adds a `mcp(<seat>/*)` deny rule to every Antigravity project except those whose only folder is that one. A project with more folders gets no seat, because it could carry material from one folder into another's room.
3. **Checked on every call.** The server re-reads the project files and refuses while any other project lacks the rule, such as one made since the last apply.

This identity is weaker than Claude Code's. It rests on the registration and on Antigravity honoring the deny rules; the server cannot see which project a call came from. All conversations on a seat share one session id, so one can release or repeat another's claim.

Not verified yet:
- that the app honors a deny rule for a server from the global config (it was verified for plugin servers, with `agy`);
- that a running app picks up changed rules without a restart.

Check both before letting Antigravity post: keep it on `direct-read`, call `huddle_whoami` from the seat's project, then try the same tool from another project and see it blocked.

## Codex

Not measured. Its gate stays `off`.
