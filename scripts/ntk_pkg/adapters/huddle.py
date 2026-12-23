"""Huddle pseudo-adapter: owns `huddle:` ids (rooms, `huddle:room:<name>`).

A room is granted the way a connector is, in a profile's `connectors` list, so
deny-by-default, allow-union, deny-wins and the inbox apply to rooms too. A
grant is the request; a human approval in huddle.json is the second key (see
huddle/policy.py).

What this adapter makes true: the `ntk-huddle` MCP server is registered (Claude
Code, local scope) in exactly the projects that have at least one room both
granted and approved, while Claude Code's huddle rung allows direct access, and
nowhere else. Sessions elsewhere don't see the tools. Registration goes through
the Claude Code adapter's helpers, the only code that runs `claude`.

Membership itself is checked by the server on every call, so a revoked grant or
approval takes effect at once; this adapter only adds or removes the
registration.

The Antigravity desktop app gets a seat per folder on the same two keys, while
its own gate is on a direct rung (antigravity_seat.py). Its state never shows as
profile drift; `plan` adds a sync act for it.
"""
import json
import os

from .. import config
from ..config import atomic_write, log_change, read_json
from ..huddle import policy, store
from . import antigravity as ag
from . import antigravity_seat as seat
from . import claude_code as cc
from .base import Adapter

SERVER = "ntk-huddle"


def server_spec():
    """(command, args, env) for the registration."""
    return ("python3", [os.path.join(config.SCRIPTS_DIR, "ntk.py"), "huddle-mcp"],
            {"NTK_HUDDLE_PLATFORM": policy.HOST})


def applied_path(data_dir):
    return os.path.join(store.huddle_dir(data_dir), "registered.json")


def load_applied(data_dir):
    """{abs folder: [room ids applied there]}: what the last apply set up."""
    d = read_json(applied_path(data_dir), {}) or {}
    return {k: [r for r in v if isinstance(r, str)] for k, v in d.items() if isinstance(v, list)}


def save_applied(data_dir, d):
    atomic_write(applied_path(data_dir), json.dumps({k: sorted(v) for k, v in sorted(d.items()) if v}, indent=1)
                 + "\n", mode=0o600)


def _current(entry):
    cmd, args, envs = server_spec()
    return bool(entry) and entry.get("command") == cmd and list(entry.get("args") or []) == args and \
        all((entry.get("env") or {}).get(k) == v for k, v in envs.items())


class HuddleAdapter(Adapter):
    name = "huddle"
    label = "ntk huddle"
    kinds = ("mcp",)
    scopes = ("project",)
    can_install = False
    enforce = True
    labels = {"plugin": "plugin", "plugins": "plugins", "connector": "huddle room", "connectors": "huddle rooms",
              "account": "account", "accounts": "accounts", "account_short": "account",
              "accounts_short": "accounts", "product": "ntk huddle", "brand": "huddle", "cli": "ntk",
              "state_file": "huddle.json"}

    def available(self):
        """On once the user has set up a huddle (huddle.json exists). File check only."""
        cfg = self._cfg()
        return bool(cfg) and os.path.exists(policy.config_path(cfg.data_dir))

    def owns(self, cid):
        return str(cid).startswith("huddle:")

    def _cfg(self):
        return config.load_config()

    def load_state(self):
        cfg = self._cfg()
        if cfg is None:
            return {"cfg": None}
        conf, problem = policy.load_config(cfg.data_dir)
        return {"cfg": cfg, "conf": conf, "problem": problem, "cj": cc.load_claude_json(),
                "applied": load_applied(cfg.data_dir)}

    def list_available(self, root):
        cfg = self._cfg()
        if cfg is None:
            return []
        conf, _ = policy.load_config(cfg.data_dir)
        return [policy.room_id(n) for n in sorted(policy.live_rooms(conf))]

    def list_plugins(self, path):
        return []

    def read_project(self, path):
        return {"connectors_off": [], "plugins_enabled": {}}

    def _key(self, state, path):
        cfg = state.get("cfg")
        ap = os.path.realpath(path)
        if cfg is None or not (ap == cfg.root or ap.startswith(cfg.root + os.sep)):
            return None
        return "." if ap == cfg.root else os.path.relpath(ap, cfg.root)

    def _approved(self, state, path):
        key = self._key(state, path)
        conf = state.get("conf") or policy.empty_config()
        live = policy.live_rooms(conf)
        return {policy.room_id(r) for r in conf["approvals"].get(key, []) if r in live}

    def _host_on(self, state, platform=policy.HOST):
        conf = state.get("conf") or policy.empty_config()
        return policy.platform(conf, platform)["rung"] in policy.DIRECT_RUNGS

    def connectors_off(self, state, path):
        if not state or state.get("cfg") is None:
            return None
        if state.get("problem"):
            return None  # locked: leave registrations alone until a human reviews huddle.json
        rooms = {policy.room_id(n) for n in policy.live_rooms(state["conf"])}
        on = set()
        if _current(cc.local_mcp_server(state["cj"], path, SERVER)):
            on = set(state["applied"].get(os.path.realpath(path), []))
        return sorted(rooms - on)

    def uncontrolled_hint(self):
        return "huddle: huddle.json changed outside ntk, so registrations are left as they are until it is reviewed"

    def connectors_mixed(self, state, path):
        """Granted rooms that stay off for a reason Apply can't fix: not yet
        approved by the user, or the host platform's gate is off."""
        if not state or state.get("cfg") is None or state.get("problem"):
            return []
        rooms = {policy.room_id(n) for n in policy.live_rooms(state["conf"])}
        if not self._host_on(state):
            return sorted(rooms)
        return sorted(rooms - self._approved(state, path))

    def discover_capabilities(self, lists, account, connectors):
        return {i: {"kind": "connector", "orgs": set()} for i in (self.list_available(None) or [])}

    def describe(self, cid, account):
        cfg = self._cfg()
        if cfg is None:
            return ""
        conf, _ = policy.load_config(cfg.data_dir)
        r = conf["rooms"].get(policy.room_of(cid) or "")
        return ("huddle room (%s): %s" % (r["tier"], r["purpose"])) if r else ""

    def _want_seat(self, state, row):
        """Should the Antigravity app have a seat for this folder?"""
        return os.path.isdir(ag.config_dir()) and bool(self._want(state, row, seat.PLATFORM)) and \
            seat.usable(row["abs"])

    def _seat_in_sync(self, state, row):
        return not os.path.isdir(ag.config_dir()) or seat.in_sync(row["abs"], self._want_seat(state, row))

    def _want(self, state, row, platform=policy.HOST):
        """Rooms the registration should serve: granted (desired on) and approved,
        while the platform's gate allows direct access."""
        if not self._host_on(state, platform):
            return set()
        approved = self._approved(state, row["abs"])
        return {c["name"] for c in row["connectors"] if not c["desired_off"] and c["name"] in approved}

    def plan(self, row, only=None):
        """Per-room acts for drift, plus one sync act when the registration doesn't
        match what it should serve (an approval or the host gate changed, which
        profiles can't show as drift). Reads files only."""
        acts = []
        for c in row["connectors"]:
            if only and c["name"] not in only:
                continue
            if c["desired_off"] != c["actual_off"] and not c.get("mixed"):
                acts.append({"kind": "connector", "item": c["name"], "old": "off" if c["actual_off"] else "on",
                             "new": "off" if c["desired_off"] else "on",
                             "cmd": "%s the %s server" % ("register" if not c["desired_off"] else "update", SERVER)})
        if acts or (only and not any(self.owns(i) for i in only)):
            return acts
        state = self.load_state()
        if state.get("cfg") is None or state.get("problem"):
            return acts
        want = self._want(state, row)
        entry = cc.local_mcp_server(state["cj"], row["abs"], SERVER)
        applied = set(state["applied"].get(os.path.realpath(row["abs"]), []))
        if (entry and not want) or (want and (not _current(entry) or want != applied)):
            acts.append({"kind": "connector", "item": "huddle:" + SERVER, "old": "registered" if entry else "none",
                         "new": "registered" if want else "none",
                         "cmd": "%s the %s server" % ("update" if want else "remove", SERVER)})
        if not self._seat_in_sync(state, row):
            on = self._want_seat(state, row)
            acts.append({"kind": "connector", "item": "huddle:antigravity-seat",
                         "old": "registered" if seat.registered(row["abs"]) else "none",
                         "new": "registered" if on else "none",
                         "cmd": "%s the Antigravity huddle seat" % ("update" if on else "remove")})
        return acts

    def apply(self, cfg, rel, row, acts, only, ctx, out):
        state = ctx.setdefault("huddle_state", self.load_state())
        if state.get("problem"):
            out("skipped huddle rooms in %s: %s" % (rel, state["problem"]))
            return 1
        ap = row["abs"]
        want = sorted(self._want(state, row))
        entry = cc.local_mcp_server(state["cj"], ap, SERVER)
        applied = state["applied"]
        rc = 0
        if want and not _current(entry):  # a changed room set with a current server only updates `applied`
            if entry:
                rc = cc.mcp_remove_local(ap, SERVER, out)
            cmd, args, envs = server_spec()
            rc = cc.mcp_add_local(ap, SERVER, cmd, args, envs, out) or rc
            if rc == 0:
                log_change(cfg, rel, "huddle:" + SERVER, "off" if not entry else "stale", "on")
                out("registered %s in %s (rooms: %s)" % (SERVER, rel, ", ".join(policy.room_of(w) for w in want)))
        elif not want and entry:
            rc = cc.mcp_remove_local(ap, SERVER, out)
            if rc == 0:
                log_change(cfg, rel, "huddle:" + SERVER, "on", "off")
                out("removed %s from %s (no approved rooms)" % (SERVER, rel))
        if rc == 0:
            if want:
                applied[os.path.realpath(ap)] = want
            else:
                applied.pop(os.path.realpath(ap), None)
            save_applied(cfg.data_dir, applied)
        state["cj"] = cc.load_claude_json()
        return self._apply_seat(cfg, rel, row, state, ctx, out) or rc

    def _apply_seat(self, cfg, rel, row, state, ctx, out):
        if self._want(state, row, seat.PLATFORM) and os.path.isdir(ag.config_dir()) and not seat.usable(row["abs"]):
            out("no Antigravity huddle seat for %s: make an Antigravity project with only this folder, then apply"
                % rel)
        if self._seat_in_sync(state, row):
            return 0
        on = self._want_seat(state, row)
        rc = seat.sync(cfg, row["abs"], on, ctx, out)
        if rc == 0:
            log_change(cfg, rel, "huddle:antigravity-seat", "off" if on else "on", "on" if on else "off")
            out("%s the Antigravity huddle seat for %s (%s); refresh MCP servers in Antigravity to load the change"
                % ("registered" if on else "removed", rel, seat.seat_name(row["abs"])))
        return rc
