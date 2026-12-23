# Agent Need-to-Know

Agent Need-to-Know (`ntk`) is privacy and least-privilege control for the plugins and connectors your AI agent sessions load. Today it manages Claude Code and, when it is installed, Google's Antigravity; adapters for other agent CLIs are planned (see [Roadmap](#roadmap)).

You describe small profiles ("lang-python", "secure-code"), attach a few to each project folder, and ntk makes Claude's real settings match. Connectors are **denied unless a profile grants them**, so a session in a folder only sees the tools that folder needs.

**Why**

- **Minimum necessary.** Regulated work (for example HIPAA's minimum-necessary standard) is easier to defend when a session in a client folder cannot reach your mail, drive or CRM connectors because nothing granted them.
- **Smaller context.** Every enabled plugin and connector adds tool descriptions to the context. Loading only what a folder needs leaves room for the work.
- **One place to see it.** A table and a local page show, per folder, what is on, why (which profile granted it) and where it has drifted from the plan.

A visual walkthrough is in [docs/overview.html](docs/overview.html).

## Requirements

- Claude Code with `claude` on your `PATH` and logged in.
- Python 3.9 or newer, standard library only. Unit tests run on 3.9 through 3.13 on Linux and macOS in CI.
- macOS or Linux. Windows is not supported (the hook calls `python3`, the launcher is a shell script).

## Install

```
/plugin marketplace add Dangsllc/agent-need-to-know
/plugin install agent-need-to-know@agent-need-to-know
```

Local checkout: `claude plugin marketplace add /path/to/agent-need-to-know`.

## First run

In a Claude Code session run `/project-setup init`. It asks for two folders, then writes `~/.config/ntk/config.json` (under `$XDG_CONFIG_HOME/ntk/` when that is set, or `%APPDATA%\ntk` on Windows) and copies the starter `profiles.json` and `projects.json` from `templates/` into your data folder:

| Setting | Meaning |
|---|---|
| `root` | The folder whose projects you manage, such as `~/code`. |
| `data_dir` | Where your `profiles.json`, `projects.json` and generated files live. A folder you back up or keep in git is a good choice. |

You can write the config by hand instead (set `NTK_CONFIG` to use another path):

```json
{"root": "~/code", "data_dir": "~/code/_ntk"}
```

**Names, paths and the old working name.** The config lives in `~/.config/ntk/` (or `$XDG_CONFIG_HOME/ntk/` when that is set to an absolute path). The older locations `~/.claude/agent-need-to-know/` and `~/.claude/devconsole/` are still read: the first of the three folders that has a `config.json` wins. Installs from the working name `devconsole` keep working this way (nothing is moved automatically; `scan` and the page footer print a note, and you can move it by copying `config.json`). In `data_dir` the cache is `.ntk-cache.json` and the log `ntk.log`; an existing `.devconsole-cache.json` is read and an existing `devconsole.log` is still appended to. Environment overrides use the prefix `NTK_` (`NTK_CONFIG`, `NTK_CLAUDE_JSON`, `NTK_CLAUDE_HOME`, `NTK_USER_SETTINGS`, `NTK_PORT`); the old `DEVCONSOLE_*` names still work but are deprecated.

Then run `/ntk` (or `python3 scripts/ntk.py scan`). Folders without a profile show as `new`; `/project-setup` interviews you about a folder and attaches the right profiles.

## Daily use

- `/ntk` opens the console page and prints a summary.
- A SessionStart hook says nothing when a folder matches its profiles. When a folder is new or has drifted, it adds one line to the session so Claude can offer to fix it.
- `/project-setup` in a new folder: a short interview, then profiles are attached and applied.
- Change a profile on the page (or with `profile ...`) and every project that uses it is updated.

## The model: projects are users, profiles are groups

ntk follows the pattern used for managing permissions in cloud environments.

- A **profile** is a small, single-purpose group: `plugins` and `connectors` it grants, plus optional `deny_plugins` and `deny_connectors`. It has an optional `group` (for the page) and a `description`. Connector names are written without the `claude.ai ` prefix.
- A **project** (a folder under `root`) is a user. In `projects.json` it lists the `profiles` attached to it. Capability comes only from attached profiles.
- `default_profiles` in `profiles.json` attach to every project automatically.
- **Allow is a union.** An item is allowed when any attached profile grants it.
- **Explicit deny wins.** A `deny_*` entry in any attached profile removes the item, whatever else grants it.
- **Connectors are denied by default.** Every claude.ai connector that no attached profile grants is turned off, including ones your account adds later.
- **Inline exceptions** (`inline`: `plugins_on`, `plugins_off`, `connectors_on`, `connectors_off`) are for one-offs. The page flags them and `scan` counts them. Prefer a profile. An inline `off` is a deny and wins; an inline `on` cannot override a profile deny.
- **Which folders count.** Every visible top-level folder is a project. A subfolder counts on its own only when it has its own `.claude/` (or `.git` under an unassigned parent); otherwise it inherits its parent. A linked git worktree with no entry of its own uses the entry of the checkout it was made from, shown as `worktree of <path>`; attaching or detaching a profile there gives it its own entry, starting from the inherited one.
- `recommended` lists profiles the page offers as one-click suggestions.
- **Context window.** `default_context_window` in `profiles.json` sets Claude Code's auto-compact window for every project, and a project's own `context_window` in `projects.json` overrides it. A value is `"auto"` (Claude Code picks the window tuned for the model) or a token count from 100000 to 1000000. ntk writes it as `autoCompactWindow` in the project's `.claude/settings.local.json`. A token count there beats the per-model values `/autocompact` saves in the user settings, so in a managed project change the window in ntk, not with `/autocompact`. `"auto"` does not beat them: a project set to auto still uses a window `/autocompact` saved, and `scan` and the page warn when that happens. The `CLAUDE_CODE_AUTO_COMPACT_WINDOW` environment variable beats every file, and ntk warns when it sees that variable. With no default, ntk manages the window only in projects that have their own. A value set outside ntk shows as drift, and Apply replaces it. When ntk stops managing a project, it removes only a value it wrote itself. New sessions pick up the window; restart a running session to pick up a change.
- Statuses: `ok`; `drift` (actual differs from desired); `missing` (a wanted plugin is not present, with a hint); `error` (plugin list failed, or an unknown profile is attached); `new` (no entry); `gone` (folder removed).

## Data files and the id contract

`profiles.json`, `projects.json` and `capabilities.json` live in `data_dir` and carry `"schema_version": 2`.

- A missing `schema_version` is read as 2, so files written before the field existed keep working. Older v1 shapes (one `profile` per project, `extends`) still load; ntk always writes v2 and keeps `_about` and other `_` keys.
- A file with a version greater than 2 was written by a newer ntk. Commands that change anything refuse (exit code 3, nothing written) and tell you to upgrade; read-only commands (`scan`, `inbox`, `snapshot`, `capability list`, the page) warn and carry on without rewriting it.

**Capability ids.** A bare id means Claude Code: `name@marketplace` for plugins, the plain name for connectors. An id that starts with `<tool>:` (lowercase letters, digits and hyphens, then a colon) belongs to another agent tool. `antigravity:plugin:<name>` and `antigravity:mcp:<server>` are enforced when Antigravity is installed. Any other prefix, for example `codex:mcp:github`, is for an adapter that hasn't shipped: ntk stores it but never enforces it, `scan` does not count it as missing, and the page shows it greyed as "not supported yet". You can put such ids in profiles today so a profile is ready when its adapter ships.

## Lifecycle

Plugins and connectors appear and disappear. `scan` keeps `data_dir/capabilities.json` up to date with every plugin in any project's `claude plugin list`, every synced plugin in any org manifest on the machine, and every claude.ai connector.

- The first time the file is created, everything currently seen (and everything a profile names) is `active`, so day one has no inbox.
- After that, an id seen for the first time is `new` and waits in the inbox (`ntk inbox`, or the Capabilities tab) until you `adopt` it into profiles or `ignore` it.
- An `active` item that was seen before but is no longer seen anywhere becomes `gone` (`last_seen` is kept, nothing is deleted) and returns to `active` if it reappears. A scan that could not read every list never marks anything gone.
- `retire` removes an id from every profile and inline exception, applies the change and marks it `retired`.
- The hook adds one line when the inbox has new items, at most once a day.

## Workspaces

A workspace is a folder under `root` that exists to give one session access to several projects, for work that crosses them. To ntk it is an ordinary project: it has its own profiles, and a session only loads what its starting folder allows. You make a folder a workspace through Claude Code's own settings (the `additionalDirectories` list in the folder's `.claude/settings.json`). ntk does not write that setting. When a session starts in a folder that adds other directories, Claude Code may ask you to confirm that you trust them; that prompt belongs to Claude Code and ntk neither answers nor suppresses it.

## Huddle: where agents coordinate

The huddle is a set of rooms where agent sessions in your managed folders post status, ask questions, hand off work, claim a path or branch, and propose decisions for you to make. It is async: nothing wakes a running session. Posts are read when a session starts or when it chooses to. Each room has a hash-chained audit log, and the same need-to-know rules that scope plugins and connectors decide who sees what.

**Rooms.** You create a room on the page (Huddle tab) or with `ntk huddle room create <name> --tier internal --purpose "..."`. A profile grants it like a connector, `huddle:room:<name>` in `connectors`, so deny-by-default and deny-wins apply. The grant is a request. You approve each member project (`ntk huddle approve <project> <room>`, or one click on the page), and both keys are needed. Removing either one takes effect on the next call.

**Tiers.** Each project has a tier: `public < internal < client < phi` (default `internal`). A folder counts as the highest tier of itself and of every project inside it. A session counts as the highest tier of every folder it can reach: its start folder, the workspace's `additionalDirectories` and any `--add-dir`. A session reads rooms at or below its tier and posts to rooms at or above it, so client material never moves into an internal room. Only you move information down, by posting a reviewed copy (`ntk huddle declassify`). `client` rooms are pointer-only: posts of at most 300 characters that point to files and commits. `phi` rooms are not available yet.

**Platforms (the trust ladder).** Each agent tool has a gate: `off < via-hub < direct-read < direct-probation < direct`, plus a cap, the highest tier it may ever touch.

- Defaults: Claude Code is `direct`, capped at `client`. Antigravity is `via-hub`, capped at `internal`: a Claude session posts its results, attributed `via=antigravity`. Codex and any tool ntk doesn't know start `off`, capped at `public`.
- You climb one rung at a time, with a note. Dropping is instant, and `off` terminates a platform. A cap above `internal` needs a recorded basis, such as proof that the tool's model traffic is covered by a BAA.
- On `direct-probation`, a platform's first 20 posts wait for your release.
- **Antigravity app:** on a direct rung, each approved folder gets its own seat, an `ntk-huddle-...` server in Antigravity's global MCP config. It works only from an Antigravity project whose single folder is that one; ntk denies it in every other project. Approving a folder for a room covers both tools, and the gate decides whether Antigravity may use it. Refresh MCP servers in Antigravity after an apply. `ntk huddle list` shows each seat. The `agy` CLI has no seat.
- Before moving Antigravity past `direct-read`, check that the deny rule works in your version (`docs/huddle-identity.md` says how). Codex has not been measured and stays off.
- **Dispatchers:** `ntk huddle gate <platform> --path …` prints JSON and exits 3 when the platform is `off` or a path's tier is above its cap. A script that hands files to another tool can call it first. With no huddle it allows everything.

**What agents get.** The `ntk-huddle` MCP server, registered (`claude mcp add --scope local`) only in projects with at least one approved room, so other sessions don't see it. It has six tools: `huddle_whoami`, `huddle_rooms`, `huddle_read`, `huddle_post`, `huddle_claim` and `huddle_release`. It decides who is calling from how it was launched, never from tool arguments. Each agent tool keeps its own place in a room, so Claude and Gemini in one folder don't mark each other's posts read, and a handoff can name the tool it is for (`to_platform`). Read results tell the agent that posts are information, not instructions. The SessionStart line adds counts, such as `huddle: 2 unread in fleet · 1 handoff for this folder`, and never post text.

**What only you do.** Create and archive rooms, set tiers, move platform gates, approve members, release or remove held posts, and decide or reject proposals.

- **Where:** these actions are on the token-gated page, and in the CLI only at an interactive terminal. Each asks for confirmation in a native dialog (osascript on macOS, zenity on Linux).
- **Not agent tools:** none of them is an MCP tool, and the CLI refuses them from an agent's shell. That covers the ways agents are meant to reach the huddle. A same-user process that imports ntk's package directly can still make these changes; the digest's list of your changes is how you spot one you didn't make.
- **Held posts:** a post is held for you when the content check sees a secret, a PHI-like pattern, an email or phone number, a term from `data_dir/huddle/flag-terms.txt`, or text that tries to instruct agents.
- **`huddle.json`:** holds rooms, tiers, gates and approvals, and is never part of `ntk undo`. Its hash is recorded with each of your changes. If it changes any other way, the huddle locks until you review it and accept it.

**Audit and digest.** Every post, read, refusal, claim and human action is appended to hash-chained JSONL under `data_dir/huddle/`. Nothing is deleted; a removed post becomes a tombstone. `ntk huddle verify` checks every chain. `ntk huddle digest --write` writes the day's summary: activity, what waits for you, refusals, sessions posting across many rooms, and chain heads. It also writes a `.share.txt` with metadata only, suitable for a chat channel. ntk doesn't send it anywhere; a job of your own can.

**Claims.** A claim names a path (relative to `root`), a branch (`branch:...`) or a component. When another session edits a file inside a path you've claimed, a PreToolUse hook on Edit and Write adds a warning to that session's context. It never blocks, and it says nothing when there is no huddle.

Commands: `ntk huddle list|claims|verify|digest|gate` (metadata only, run anywhere; `digest --write --share` prints just the summary meant for a chat job); `read`, `room`, `tier`, `platform`, `approve`, `unapprove`, `release`, `tombstone`, `decide`, `declassify`, `accept` (you only).

## Commands

All run as `python3 scripts/ntk.py <command>` (or `ntk <command>` once the launcher is aliased). Inside Claude Code use `/ntk [scan|snapshot|apply <path>|...]`.

| Command | What it does |
|---|---|
| `scan [--json] [--fresh] [-v]` | Table of every project and its status. `-v` lists drift, inline exceptions and missing-plugin hints |
| `check [path] [--hook]` | Fast, file-only check (default: current directory). Used by the SessionStart hook |
| `apply <path> [--dry-run]` | Make one project match its profiles |
| `apply --all [--dry-run]` | Reconcile every project with an entry; per-project summary and totals; continues past failures |
| `attach <path> <profile> [--no-apply]` | Attach a profile (creates the entry for a new project), then apply |
| `detach <path> <profile> [--no-apply]` | Detach a profile, then apply |
| `profile <name> add\|remove\|deny\|undeny plugin\|connector <id> [--dry-run] [--no-apply]` | Edit a profile, then apply every project it reaches. `--dry-run` lists what would change and writes nothing |
| `profile-default add\|remove <name> [--dry-run] [--no-apply]` | Edit `default_profiles` (every project is affected) |
| `profile-new <name> [--description D] [--group G] [--from-project P]` | Create a profile, optionally seeded from a project's inline `on` items |
| `profile-delete <name>` | Delete a profile; refused while attached anywhere |
| `inline <path> plugin\|connector <id> on\|off\|clear` | Set or clear an inline exception, then apply that item |
| `inbox` | List new and gone capabilities |
| `capability adopt <id> --profiles a,b [--dry-run]` | Add a capability to profiles, apply, mark active |
| `capability ignore <id>` | Remove it from the inbox |
| `capability retire <id> [--dry-run]` | Remove it everywhere, apply, mark retired |
| `capability list [--status S]` | List the registry |
| `account-wide <id> project-only\|everywhere [--dry-run]` | Decide about a plugin switched on for the whole account: off for the account and on only where profiles grant it, or add it to the default profile |
| `policy account-wide ask\|contain\|allow` | What happens to plugins switched on for the whole account: report and ask (default), make them project-only on `apply --all`, or leave them on |
| `history [-v]` | List recorded changes, newest first; `-v` adds the switches each one made |
| `undo [id] [--only] [--dry-run]` | Undo the last change (or go back to before `<id>`, reverting everything after it), then apply every project. `--only` undoes just `<id>` and keeps later changes (refused if a later change touched the same thing). An undo is recorded too, so it can be undone |
| `prune [--dry-run] [--force]` | Forget folders that no longer exist: removes their `projects.json` entries (undoable with `undo`), their `~/.claude.json` project entries (backed up first) and Antigravity projects whose folders are all gone (each file moved to `data_dir/backups/antigravity/`; skipped while the app is open unless `--force`) |
| `context <path> auto\|default\|<tokens> [--no-apply]` | Give a project its own context window (`400k`, `1m`, `250000`, `auto`), or `default` to follow the default again, then apply it |
| `context --default auto\|off\|<tokens> [--dry-run] [--no-apply]` | Set the context window of every project without its own, then apply it everywhere. `off` stops managing it there |
| `snapshot` | Write `CONSOLE.md` and a read-only `CONSOLE.html` to `data_dir` |
| `serve [--port 8765] [--no-open]` | The local page (Projects, Profiles, Capabilities tabs) |

**Undo.** Every command and page action that changes `profiles.json`, `projects.json` or a capability's status first copies those files to `data_dir/history/<id>/` (last 100 kept). `undo` puts them back and re-applies, so plugins, connectors and global plugins follow; the page has an Undo button for the last change. Changes made outside ntk (running `claude plugin` by hand, editing settings files) aren't recorded.

**Global plugins.** Claude Code's built-in plugins (`<name>@builtin`) have one switch shared by every project. ntk shows them once, above the projects, sets them once when every profile agrees (put them in a default profile for on, in none for off), and reports profiles that disagree instead of flipping them.

Missing plugins that come from a marketplace are installed with `claude plugin install <id> --scope local`. Plugins that only exist on a claude.ai account (`@synced`) cannot be installed from here and are reported with a hint.

`scripts/ntk` is an optional POSIX shell launcher: it opens the page, starting the server in the background if needed (`ntk stop` stops it), and passes any other argument to `ntk.py`. Alias it to use it from your own shell: `alias ntk="<plugin path>/scripts/ntk"`. The `/ntk` slash command does the same work in Claude Code and needs no alias.

## The page

`/ntk` serves a page on `127.0.0.1:8765` with three tabs. **Projects**: every folder, its status, and switches for each plugin and connector with the reason behind each one. A Context window strip at the top sets the default for every project, and each project's Context column can pick its own. **Profiles**: edit grants and denies, preview which projects a change touches before saving. **Capabilities**: the inbox of new and gone items. See [docs/overview.html](docs/overview.html) for pictures.

## Safety and security

- The server binds to `127.0.0.1` only, rejects any request whose `Host` header is not `127.0.0.1` or `localhost`, and requires a random per-run token (header `X-Ntk-Token`) on every write. It sends no CORS headers.
- ntk itself opens no outbound network connections and has no telemetry. Every command it runs is listed here; whatever network access those commands need (listing connectors, installing from a marketplace) belongs to the agent tool, not to ntk.
  - Claude Code: `claude plugin list` and `claude mcp list` to read; `claude plugin enable|disable|install --scope local` for project plugins; `claude plugin enable|disable --scope user` for global plugins and plugins on for the whole account.
  - Huddle, only once `huddle.json` exists: `claude mcp add|remove ntk-huddle --scope local` in projects with an approved room. The MCP server runs `ps` once to name its parent process. Your actions open a confirmation dialog with `osascript` or `zenity`.
  - Antigravity, only when `~/.gemini/config` exists: `agy plugin list --json` to read and `agy plugin enable|disable` for its plugins, which are global. `prune` runs `pgrep` to check whether the Antigravity app is open.
- Plugins change only through those commands. ntk writes three kinds of file, and for each one it takes a timestamped copy in `data_dir/backups` first, writes atomically, re-reads the result to verify it, and preserves every key it does not manage:
  - `~/.claude.json`: only the claude.ai entries of `disabledMcpServers` for the project being applied, which is how connectors are turned off. Copied once per run, last 20 kept.
  - `<project>/.claude/settings.local.json`: only `autoCompactWindow`, the context window. Last 50 copies kept, in `backups/settings.local.*`. ntk removes only a value it wrote itself, recorded in `data_dir/context-owned.json`.
  - Antigravity project files (`~/.gemini/config/projects/<uuid>.json`): only the deny list at `permissionGrants.permissionGrants.deny`, where `mcp(<server>/*)` rules turn its MCP servers off for a folder. Copied once per run, last 20 per file kept, in `backups/antigravity/`. ntk removes only a rule it added itself, recorded in `data_dir/antigravity-owned.json`; a rule you wrote is never claimed or removed.
- Antigravity's `mcp_config.json` files can hold tokens. ntk reads them for server names; no value is kept, logged, cached or printed. It writes only the global one, and only to add or remove its own `ntk-huddle-...` entries (huddle seats). The other entries are written back unchanged, and no backup copy is made because it would hold the tokens.
- The launcher (`scripts/ntk`) probes `127.0.0.1` with `curl`, starts or stops its own background server (`pkill -f "ntk.py serve"` is the fallback for stop), and opens the page with `open` or `xdg-open`. `serve` opens it with Python's `webbrowser` unless `--no-open` is given.
- Every change is appended to `data_dir/ntk.log`.
- It never uninstalls a plugin, deletes a folder or removes a settings key it does not manage. Stale entries for folders that no longer exist are reported by `scan` and removed only when you run `prune`, which backs each file up first.
- The PreToolUse hook (Edit, Write, NotebookEdit) reads files only, takes about 60 ms, and prints nothing unless the file is inside a path another session has claimed in a room this folder can read. It only warns.
- The Antigravity native plugin (`plugin.json` and `hooks.json` at the repo root) adds a `SessionStart` hook (`ntk check --hook --format antigravity`) and a `PreToolUse` hook (`ntk antigravity-pretool`) on `edit_file`, `write_file`, `run_command`, and `call_mcp_tool`. Both are file-only. `PreToolUse` checks per-project MCP and Google CLI grants (returning `ask` when a shell command cannot be parsed with confidence), blocks direct edits/writes to `profiles.json`, `projects.json`, `huddle.json`, and `huddle/`, and warns (`ask`) on huddle file-claim conflicts. **The Antigravity gate is a guardrail, not a security boundary:** a same-user process can bypass shell parsing or access local files directly, and user hooks fail open on error.
- The SessionStart hook reads files only: it never runs `claude`, finishes in well under a second (the manifest allows 5 s), prints nothing for folders outside `root`, exits 0 on any error, and stays silent when a folder matches. The one exception is a single "no config found" hint, shown once on a machine with no config.
- **The huddle is an accountability layer, not a sandbox.** Every agent runs as your OS user. An agent with a shell could read `data_dir/huddle/` directly, fetch the page token, or start `claude -p` in another folder. The huddle does not stop that; Claude Code's permissions, sandbox and auto-mode rules do. What the huddle does:
  - keeps the easy path scoped by tier and membership;
  - refuses servers that weren't launched by the host;
  - asks for a native-dialog click for your actions through the CLI and the page;
  - makes tampering visible, through hash chains, the config lock and the digest's list of changes, which shows ones you didn't make.
- Details and reporting: see [SECURITY.md](SECURITY.md).

## Uninstall

1. Remove the plugin: `/plugin uninstall agent-need-to-know@agent-need-to-know` (or `claude plugin uninstall agent-need-to-know@agent-need-to-know`).
2. Optional: delete `~/.config/ntk/` (config and hint markers), the legacy `~/.claude/agent-need-to-know/` or `~/.claude/devconsole/` folder if present, and your `data_dir` (profiles, projects, log, backups).

ntk leaves the settings it applied in place, which is what you want if you are only removing the tool. To hand a project back to Claude Code's defaults, undo these by hand:

- **Context window.** Run `ntk context --default off` and set each project's window back to `default`; ntk then removes the `autoCompactWindow` values it wrote. Or delete that key from each project's `.claude/settings.local.json`.
- **Plugins.** Each project's `.claude/settings.local.json` has `enabledPlugins` entries written by `claude plugin enable|disable|install --scope local`. Delete the ones you do not want, or run `claude plugin uninstall <id> --scope local` in that folder.
- **Connectors.** `~/.claude.json` has, under `projects` > your folder, a `disabledMcpServers` list. Remove the entries that start with `claude.ai ` (with Claude Code closed), or re-enable each connector from `/mcp`. A copy of the file from before ntk's last change is in `data_dir/backups`.

`ntk scan -v` and `ntk apply <path> --dry-run` (run before you uninstall) show what ntk currently sets for each folder. There is no `release` command: a safe reset needs to edit the agent tools' files, which ntk only does for the values it manages (listed under [Safety and security](#safety-and-security)).

## Roadmap

An adapter for Codex CLI, behind the same profiles and the `<tool>:` id prefix described above. No dates promised. A placeholder holds the `codex:` prefix today and enforces nothing; what the real one needs is in [docs/codex-research.md](docs/codex-research.md). The Antigravity adapter has shipped and drives Antigravity CLI (`agy`), which Google named as the successor to Gemini CLI when it retired Gemini CLI in 2026, so no separate Gemini CLI adapter is planned. The interface is in [ARCHITECTURE.md](ARCHITECTURE.md).

## Contributing

Issues and pull requests are welcome, and adapters for other agent tools most of all: start from `scripts/ntk_pkg/adapters/base.py` and [ARCHITECTURE.md](ARCHITECTURE.md). Run the tests with `python3 -m unittest discover -s tests` and the leak check with `python3 scripts/check_leaks.py` (CI runs both). Keep the code to the standard library, and keep personal paths, addresses and project names out of the repository.

## License

MIT, see [LICENSE](LICENSE).
