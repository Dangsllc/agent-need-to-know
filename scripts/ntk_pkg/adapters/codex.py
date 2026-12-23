"""Codex CLI adapter: a placeholder that holds the `codex:` id prefix.

It enforces nothing yet (`enforce = False`): `codex:` ids in profiles stay
shown-but-not-enforced, exactly as before this file existed, and its plan and
apply do nothing. It is listed only on machines where Codex is installed
(~/.codex exists; NTK_CODEX_HOME overrides the path).

What a real adapter would do (see docs/codex-research.md):
- MCP servers: Codex reads `[mcp_servers.<name>]` from ~/.codex/config.toml and
  from project `.codex/config.toml` files, the latter only in projects the user
  marked trusted, with the file closest to the working folder winning. Per-folder
  scoping would mean writing `enabled = false` overrides into a project's
  `.codex/config.toml`, after a backup, keeping every other key.
- The huddle: Codex stays `off` on the trust ladder until how it launches MCP
  servers (cwd, parent process, environment) has been measured the way
  docs/huddle-identity.md measured Claude Code.
"""
import os

from ..config import env
from .base import Adapter


def codex_home():
    return env("CODEX_HOME") or os.path.expanduser("~/.codex")


class CodexAdapter(Adapter):
    name = "codex"
    label = "Codex CLI"
    kinds = ("mcp",)
    scopes = ("project", "global")
    can_install = False
    enforce = False  # placeholder: never enforced until the adapter is written
    labels = {"plugin": "plugin", "plugins": "plugins", "connector": "MCP server", "connectors": "MCP servers",
              "account": "account", "accounts": "accounts", "account_short": "account",
              "accounts_short": "accounts", "product": "Codex CLI", "brand": "Codex", "cli": "codex",
              "state_file": "~/.codex/config.toml"}

    def available(self):
        return os.path.isdir(codex_home())

    def owns(self, cid):
        return str(cid).startswith("codex:")

    def list_plugins(self, path):
        return []

    def read_project(self, path):
        return {"connectors_off": [], "plugins_enabled": {}}

    def uncontrolled_hint(self):
        return "codex: ntk does not manage Codex yet (ids are shown, not enforced)"

    def plan(self, row, only=None):
        return []

    def apply(self, cfg, rel, row, acts, only, ctx, out):
        return 0
