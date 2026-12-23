"""Huddle seats for the Antigravity desktop app.

The app starts each MCP server in its global mcp_config.json once, for every
project and conversation, with `/` as the working folder (docs/huddle-identity.md).
So a server can't tell from its launch which folder is asking. Instead ntk
registers one server per folder, a seat:

- the folder is in the registration (NTK_HUDDLE_FOLDER), written by ntk;
- `mcp(<seat>/*)` is denied in every Antigravity project except those whose only
  folder is that one. A project holding more folders could carry material from
  one into the other's rooms, so it gets no seat;
- the running server repeats that check on every call (`problem`) and refuses
  while any other project lacks the deny rule, for example one made since the
  last apply.

Seat servers and their rules are recognised by name (`ntk-huddle-...`), so no
ownership file is needed. mcp_config.json can hold tokens: other entries are
written back as they were, and no copy, log line or message carries a value.
"""
import hashlib
import json
import os
import re
import shutil

from .. import config
from ..config import atomic_write, env
from . import antigravity as ag
from .claude_code import detect_indent

PREFIX = ag.SEAT_PREFIX
PLATFORM = ag.NAME
_KEY = "huddle-seat"  # the owner name handed to ag._edit_project


def seat_name(folder):
    """Short (tool names have length limits) and unique per folder."""
    ap = os.path.realpath(folder)
    slug = re.sub(r"[^a-z0-9]+", "-", os.path.basename(ap).lower()).strip("-")[:20].strip("-")
    return "%s%s-%s" % (PREFIX, slug or "root", hashlib.sha256(ap.encode("utf-8")).hexdigest()[:6])


def config_file():
    # the app keeps a symlink to this file; realpath so a write never replaces a link
    return os.path.realpath(os.path.join(ag.config_dir(), "mcp_config.json"))


def spec(folder):
    e = {"NTK_HUDDLE_PLATFORM": PLATFORM, "NTK_HUDDLE_FOLDER": os.path.realpath(folder)}
    if env("CONFIG"):  # an app started from the Dock doesn't have the shell's variables
        e["NTK_CONFIG"] = env("CONFIG")
    # absolute, because such an app doesn't have the shell's PATH either
    return {"command": shutil.which("python3") or "/usr/bin/python3",
            "args": [os.path.join(config.SCRIPTS_DIR, "ntk.py"), "huddle-mcp"], "env": e}


def _load():
    """-> (text, data). A missing or empty file is an empty config. Raises
    ValueError on anything else that isn't the expected shape."""
    try:
        with open(config_file(), encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        text = ""
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
        raise ValueError("unexpected shape")
    return text, data


def registered(folder):
    try:
        e = _load()[1].get("mcpServers", {}).get(seat_name(folder))
    except (ValueError, OSError):
        return None
    return e if isinstance(e, dict) else None


def current(entry, folder):
    if not entry:
        return False
    want, envs = spec(folder), entry.get("env") or {}
    cmd = entry.get("command")
    return isinstance(cmd, str) and os.path.isabs(cmd) and os.path.exists(cmd) and \
        entry.get("args") == want["args"] and \
        all(envs.get(k) == want["env"][k] for k in ("NTK_HUDDLE_PLATFORM", "NTK_HUDDLE_FOLDER"))


# ------------------------------------------------------------- project scoping
def _alone(p, folder):
    return p["ok"] and p["folders"] == [os.path.realpath(folder)]


def _denied(p, folder):
    return ag.STAR in p["deny"] or ag.rule_for(seat_name(folder)) in p["deny"]


def usable(folder):
    """Is there an Antigravity project with this folder and no other?"""
    return any(_alone(p, folder) for p in ag.read_projects())


def problem(folder):
    """Why this seat can't be trusted right now, or None. File-only; the server
    asks on every call."""
    ps = ag.read_projects()
    if not any(_alone(p, folder) for p in ps):
        return "no Antigravity project has this folder and no other"
    open_ = [p["name"] for p in ps if not _alone(p, folder) and not _denied(p, folder)]
    if open_:
        return ("other Antigravity projects can reach this seat (%s); ask the user to run `ntk apply`"
                % ", ".join(sorted(open_)[:3]))
    return None


def in_sync(folder, want):
    """Do the registration and the deny rules match `want`?"""
    e = registered(folder)
    if not want:
        return e is None
    if not current(e, folder):
        return False
    return all(_denied(p, folder) != _alone(p, folder) or ag.STAR in p["deny"] for p in ag.read_projects())


# --------------------------------------------------------------------- writing
def _write_entry(folder, entry):
    """Add, replace or (entry None) remove this folder's seat, leaving the rest."""
    text, data = _load()
    name = seat_name(folder)
    servers = data.setdefault("mcpServers", {})
    if entry is None:
        servers.pop(name, None)
    else:
        servers[name] = entry
    body = json.dumps(data, indent=detect_indent(text) if text.strip() else 2, ensure_ascii=False)
    atomic_write(config_file(), body + ("\n" if text.endswith("\n") or not text else ""),
                 mode=None if text else 0o600)
    if registered(folder) != entry:
        raise RuntimeError("the change did not stick")


def _set_rules(cfg, folder, on, ctx, out):
    """Deny the seat in every project but the folder's own; `on` False removes
    the rule everywhere. -> ok"""
    rule, ok = ag.rule_for(seat_name(folder)), True
    for p in ag.read_projects():
        want = {rule} if on and not _alone(p, folder) else set()
        mine = {_KEY: [rule]} if rule in p["deny"] else {}
        done, _ = ag._edit_project(cfg, p["file"], _KEY, want, mine, ctx, out)
        # a file in a shape ntk doesn't know only matters when it needed the rule
        ok = ok and (done or not want)
    return ok


def sync(cfg, folder, want, ctx, out):
    """Make the seat match `want`. Rules go in before the registration and come
    out after it, so the seat is never reachable from another project. -> rc"""
    try:
        if want:
            if not _set_rules(cfg, folder, True, ctx, out):
                out("no Antigravity huddle seat for %s: a project file could not take the deny rule"
                    % os.path.basename(folder))
                return 1
            if not current(registered(folder), folder):
                _write_entry(folder, spec(folder))
        else:
            if registered(folder) is not None:
                _write_entry(folder, None)
            _set_rules(cfg, folder, False, ctx, out)
    except Exception as e:  # noqa: BLE001  (never echo file contents: they can hold tokens)
        out("FAILED Antigravity huddle seat for %s: %s" % (os.path.basename(folder), type(e).__name__))
        return 1
    return 0
