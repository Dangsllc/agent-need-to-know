# Security

## What ntk is, for threat modeling

A local tool that reads and edits which plugins and connectors Claude Code loads per project folder. It handles no credentials and no project content, and makes no network calls of its own. Its power is configuration: turning a plugin or a claude.ai connector on for a folder widens what a session can reach, so the question is who can make ntk do that.

## What the server exposes

`ntk serve` (the page) listens on `127.0.0.1` only.

- Reads: the page (`GET /`) and the state (`GET /api/state`): folder names under your `root`, profile contents, plugin and connector names, org names and short ids from your Claude account files. No file contents, no credentials.
- Writes: `POST /api/*` can attach and detach profiles, edit profiles, set inline exceptions, set context windows, run apply, and adopt, ignore or retire capabilities. These run the same code as the command line.
- Guards: every request must carry a `Host` of `127.0.0.1` or `localhost` (defeats DNS rebinding); every write must carry the per-run random token in `X-Ntk-Token`, compared in constant time. No CORS headers are sent, so another website cannot make a cross-origin write that carries the custom header. Responses are `no-store`.
- The token is embedded in the page served to local clients, so any process on your machine that can fetch `http://127.0.0.1:<port>/` can obtain it. That process could edit the same files directly, so this is not a privilege boundary; do not run the server on a machine with untrusted local users.
- A bad write payload returns 400; unexpected errors return 500 with a message and no stack trace.

## What it touches

- `claude plugin list|enable|disable|install --scope local` and `claude mcp list`, run with arguments ntk builds from your profiles (no shell, no string interpolation into a shell).
- `~/.claude.json`: only the claude.ai entries of `disabledMcpServers` for one project, after a backup, atomically, verified.
- A project's `.claude/settings.local.json`: only the `autoCompactWindow` key, and only when a context window is set in ntk, after a backup, atomically, verified. Every other key is kept. A value is removed only if ntk wrote it (recorded in `data_dir/context-owned.json`).
- Read-only: Claude settings files (`enabledPlugins`) and org-sync plugin manifests.
- Its own files in `data_dir` and its config folder (`~/.config/ntk/` by default, or a legacy `~/.claude/agent-need-to-know/` or `~/.claude/devconsole/`).

The SessionStart hook is file-only: it never runs `claude`, never opens a socket, and exits 0 on any error. The same holds for the PreToolUse claim warning on file edits. It adds a line to the session only when the file is inside another session's claim, and it never blocks.

## Antigravity hooks

The root `plugin.json` and `hooks.json` wire Antigravity's `SessionStart` (`ntk check --hook --format antigravity`) and `PreToolUse` (`ntk antigravity-pretool`) hooks. Both are file-only and never shell out to `agy` or `claude`.

- **What `PreToolUse` checks:** per-project MCP server calls (`call_mcp_tool`), per-project Google Workspace CLI invocations (`gmail`, `gcalendar`, `gdrive`, `gdocs`, `gsheets`, `gslides` in `run_command`, including wrapped and compound shell commands), direct write protection on `profiles.json`, `projects.json`, `huddle.json`, and `huddle/`, and huddle file-claim warnings (`ask`) on `edit_file`/`write_file`. When a shell command cannot be parsed with confidence (for example dynamic `$var` in command position, dynamic `eval` or `bash -c`, or unterminated quotes), it returns `ask` rather than silently allowing it. Read-only shell commands that mention those files are allowed.
- **This gate is a guardrail, not a security boundary.** Every agent runs as your OS user. A determined same-user process can bypass shell parsing (for example via an interpreter calling OS APIs or subprocesses, obfuscated commands, or direct writes outside the matched tools), and user/workspace hooks in Antigravity fail open on crash or invalid output. OS-level sandboxing, Antigravity's own permission rules, and human review remain the real boundary.

## The huddle

The huddle (`ntk huddle`, the `ntk-huddle` MCP server, the page's Huddle tab) lets agent sessions post to rooms and read them. It is meant to make coordination scoped and auditable by default. Against a local agent that wants to get around it, it is not a security boundary.

- **Identity:** taken from the server's launch context. That is the cwd, and `CLAUDE_PROJECT_DIR`, which must match it. The parent process must be the host binary. Tool arguments never count. A server started from a shell runs with every call refused. The Antigravity app starts servers without a folder, so there the folder comes from the registration ntk wrote, and deny rules in the other Antigravity projects keep them off that seat. That is weaker: it relies on Antigravity honoring those rules. Measurements are in `docs/huddle-identity.md`.
- **Flow:** tiers (no read-up, no write-down) and platform caps are checked on every call, along with membership (a profile grant plus a human approval). Refusals are audited.
- **Human-only actions** are not exposed as MCP tools. In the CLI they need an interactive terminal; on the page they need the per-run token. Both also need a click in a native dialog that ntk's own process opens.
- **What that gate covers:** the paths an agent is meant to use, the MCP tools and the `ntk huddle` command. It does not cover a same-user process that imports ntk's Python package and calls the functions behind those actions, or that edits the files. Such a process can do anything you can, and the config lock does not trip, because it would write the hash too. The `via` label on a human action is recorded but not proven.
- **What catches such a change:** the daily digest lists every room, tier, gate and approval change and every decision ("Your changes"). A change you don't recognise is the signal. Keeping agents from running arbitrary Python against `data_dir` is the job of Claude Code's permissions, sandbox and auto-mode rules.
- **Integrity:** room logs, the audit log and the config log are append-only and hash-chained. `huddle.json` is checked against the config log on every call, and a mismatch locks the huddle until a human accepts the file. A same-user process could rewrite a whole chain; the daily digest records chain heads so a rewrite shows later.
- **Content:** posts are checked for secrets, PHI-like patterns, contact details, listed terms and text that instructs agents. Matches are held for review. This is pattern matching and will miss paraphrase; the tier rule is the primary control.
- **Exposure:** the page shows post bodies, held ones included, to anything that can fetch it locally. Like the files under `data_dir/huddle/`, that is readable by any process running as you.

## Out of scope

Anyone who can write your data files or `~/.claude.json` already controls your agent configuration. ntk does not defend against that, and does not sandbox the plugins or connectors it enables.

## Reporting a vulnerability

Please report privately through GitHub security advisories: open the repository's **Security** tab at `https://github.com/Dangsllc/agent-need-to-know/security/advisories/new` and choose **Report a vulnerability**. Do not file a public issue for a security problem. Include the version, what you did and what you expected. Expect an acknowledgement within a few days; there is no bug bounty.

Supported versions: the latest release.
