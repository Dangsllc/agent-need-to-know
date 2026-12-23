"""Huddle policy: sensitivity tiers, platform gates (the trust ladder), the
huddle.json config and who may read or post where.

Pure decisions plus the config file. Nothing here runs a program.

Rules:
- Tiers: public < internal < client < phi, set per project in huddle.json
  (not projects.json: lowering a tier is the move that would let material flow
  down, so it sits behind the same lock as gates). A folder's tier is the highest of
  its own project's tier and that of every project nested beneath it (a session
  started there can reach them). A session's tier is the highest over every
  folder it can reach: its start folder, the workspace's additionalDirectories
  and any --add-dir.
- Flow: a session reads rooms at or below its tier and posts to rooms at or above
  it, so information never moves down. Only a human moves it down, by releasing
  a reviewed copy.
- Platform gate: each agent tool has a rung (off < via-hub < direct-read <
  direct-probation < direct) and a max_tier. A platform never touches a room
  above its max_tier. Raising max_tier above `internal` needs a recorded basis.
  Climbing is one rung per human action; dropping is instant.
- Membership: a profile grant (`huddle:room:<name>` in a profile's connectors)
  is the request; a human approval in huddle.json is the second key. Both are
  needed, and removing either revokes at once.
- huddle.json is written only through save_config, which appends the file's hash
  to the hash-chained config log. If the file on disk does not match the last
  recorded hash, every check fails closed until a human re-accepts it.
"""
import hashlib
import json
import os
import sys
import time

from ..config import atomic_write, read_json
from . import store

TIERS = ("public", "internal", "client", "phi")
RUNGS = ("off", "via-hub", "direct-read", "direct-probation", "direct")
DIRECT_RUNGS = ("direct-read", "direct-probation", "direct")
HOST = "claude-code"  # the hub platform: the only one that may post on another's behalf
ROOM_ID_PREFIX = "huddle:room:"
KINDS = ("note", "status", "question", "handoff", "proposal", "claim", "release")
PHASE1_MAX_ROOM_TIER = "client"  # decision D2: no phi rooms in Phase 1
POINTER_ONLY = ("client", "phi")  # pointer-only rooms: short bodies, stricter flags
POINTER_BODY_MAX = 300
BODY_MAX = 4000
PROBATION_DEFAULT = 20
RETENTION_DAYS = {"public": 90, "internal": 90, "client": 30, "phi": 30}

DEFAULT_PLATFORMS = {
    "claude-code": {"rung": "direct", "max_tier": "client",
                    "basis": "default: the host every managed folder already runs"},
    "antigravity": {"rung": "via-hub", "max_tier": "internal", "basis": ""},
    "codex": {"rung": "off", "max_tier": "public", "basis": ""},
}
NEW_PLATFORM = {"rung": "off", "max_tier": "public", "basis": ""}


class Refused(Exception):
    """An action the policy does not allow. The message is safe to show the agent."""


def rank(tier):
    try:
        return TIERS.index(tier)
    except ValueError:
        raise ValueError("unknown tier %r (one of %s)" % (tier, ", ".join(TIERS)))


def norm_tier(t, default="internal"):
    return t if t in TIERS else default


def max_tier(tiers, default="internal"):
    ts = [t for t in tiers if t in TIERS]
    return max(ts, key=rank) if ts else default


def room_id(name):
    return ROOM_ID_PREFIX + name


def room_of(cid):
    return cid[len(ROOM_ID_PREFIX):] if isinstance(cid, str) and cid.startswith(ROOM_ID_PREFIX) else None


# ---------------------------------------------------------------- config file
def config_path(data_dir):
    return os.path.join(data_dir, "huddle.json")


def config_log_path(data_dir):
    return os.path.join(store.huddle_dir(data_dir), "config-log.jsonl")


def _file_hash(path):
    try:
        with open(path, "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()
    except OSError:
        return None


def empty_config():
    return {"schema_version": 1, "default_tier": "internal", "tiers": {}, "rooms": {}, "platforms": {},
            "approvals": {}}


def _norm(conf):
    c = conf if isinstance(conf, dict) else {}
    out = empty_config()
    for k in ("_about",):
        if k in c:
            out[k] = c[k]
    for n, r in (c.get("rooms") or {}).items():
        if isinstance(r, dict) and store.ROOM_RE.match(n):
            tier = norm_tier(r.get("tier"))
            out["rooms"][n] = {"tier": tier, "purpose": str(r.get("purpose") or ""),
                               "created": r.get("created"), "archived": bool(r.get("archived")),
                               "retention_days": int(r.get("retention_days") or RETENTION_DAYS[tier])}
    for n, p in (c.get("platforms") or {}).items():
        if isinstance(p, dict):
            out["platforms"][n] = {"rung": p.get("rung") if p.get("rung") in RUNGS else "off",
                                   "max_tier": norm_tier(p.get("max_tier"), "public"),
                                   "basis": str(p.get("basis") or ""),
                                   "probation_limit": int(p.get("probation_limit") or PROBATION_DEFAULT)}
    out["default_tier"] = norm_tier(c.get("default_tier"))
    for k, t in (c.get("tiers") or {}).items():
        if isinstance(k, str) and t in TIERS:
            out["tiers"][k] = t
    for k, rooms in (c.get("approvals") or {}).items():
        if isinstance(rooms, list):
            out["approvals"][k] = sorted({r for r in rooms if isinstance(r, str)})
    return out


def load_config(data_dir):
    """-> (config, problem). problem is None when huddle.json is absent (empty
    config, nothing granted) or matches the config log. Otherwise it says what is
    wrong, and callers must fail closed (policy.check_config does)."""
    path = config_path(data_dir)
    if not os.path.exists(path):
        return empty_config(), None
    conf = _norm(read_json(path, {}))
    recs = store.read_all(config_log_path(data_dir))
    last = next((r for r in reversed(recs) if not r.get("_broken") and r.get("config_hash")), None)
    actual = _file_hash(path)
    if last is None:
        return conf, "huddle.json exists but was never saved through ntk"
    if last["config_hash"] != actual:
        return conf, "huddle.json was changed outside ntk after %s" % time.strftime(
            "%Y-%m-%d %H:%M", time.localtime(last.get("ts", 0)))
    return conf, None


def save_config(data_dir, conf, action, note="", via="page"):
    """The only writer of huddle.json: write it, then record its hash with the
    human action that produced it. -> the config-log record."""
    path = config_path(data_dir)
    atomic_write(path, json.dumps(_norm(conf), indent=2, ensure_ascii=False) + "\n", mode=0o600)
    return store.append(config_log_path(data_dir), {
        "kind": "config", "action": action, "note": note, "by": "human", "via": via,
        "config_hash": _file_hash(path)})


def platform(conf, name):
    p = dict(DEFAULT_PLATFORMS.get(name, NEW_PLATFORM), probation_limit=PROBATION_DEFAULT)
    p.update((conf.get("platforms") or {}).get(name) or {})
    return p


def platforms(conf):
    names = list(DEFAULT_PLATFORMS) + [n for n in (conf.get("platforms") or {}) if n not in DEFAULT_PLATFORMS]
    return {n: platform(conf, n) for n in names}


def live_rooms(conf):
    return {n: r for n, r in (conf.get("rooms") or {}).items() if not r.get("archived")}


# ------------------------------------------------------- human config changes
def create_room(conf, name, tier, purpose):
    if not store.ROOM_RE.match(name or ""):
        raise Refused("room names are lowercase letters, digits and hyphens, at most 40 characters")
    if name in conf["rooms"] and not conf["rooms"][name].get("archived"):
        raise Refused("room %s already exists" % name)
    if rank(tier) > rank(PHASE1_MAX_ROOM_TIER):
        raise Refused("%s rooms are not available in this version (highest: %s)" % (tier, PHASE1_MAX_ROOM_TIER))
    if not (purpose or "").strip():
        raise Refused("a room needs a purpose: one line saying what it coordinates")
    conf["rooms"][name] = {"tier": tier, "purpose": purpose.strip(), "created": round(time.time()),
                           "archived": False, "retention_days": RETENTION_DAYS[tier]}
    return conf


def archive_room(conf, name):
    if name not in conf["rooms"]:
        raise Refused("no room %s" % name)
    conf["rooms"][name]["archived"] = True
    return conf


def set_platform(conf, name, rung=None, tier=None, basis=None):
    """Human gate change. Up the ladder one rung at a time with a note (the
    caller records it); down at once. max_tier above internal needs a basis."""
    cur = platform(conf, name)
    new = dict(cur)
    if rung is not None:
        if rung not in RUNGS:
            raise Refused("rung must be one of %s" % ", ".join(RUNGS))
        if RUNGS.index(rung) > RUNGS.index(cur["rung"]) + 1:
            raise Refused("climb one rung at a time: %s is next after %s"
                          % (RUNGS[RUNGS.index(cur["rung"]) + 1], cur["rung"]))
        new["rung"] = rung
    if tier is not None:
        rank(tier)
        if rank(tier) > rank("internal") and rank(tier) > rank(cur["max_tier"]) and not (basis or "").strip():
            raise Refused("raising %s above internal needs a recorded basis, such as written proof "
                          "that its model traffic is covered by a BAA" % name)
        new["max_tier"] = tier
    if basis is not None:
        new["basis"] = basis.strip()
    conf.setdefault("platforms", {})[name] = {k: new[k] for k in ("rung", "max_tier", "basis", "probation_limit")}
    return conf


def set_tier(conf, project_key, tier):
    """A project's tier (`default` removes it, so the default applies)."""
    if not isinstance(project_key, str) or not project_key or project_key.startswith("/") \
            or ".." in project_key.split("/"):
        raise Refused("a tier is set on a folder path relative to root, such as clients/acme")
    if tier == "default":
        conf["tiers"].pop(project_key, None)
        return conf
    rank(tier)
    conf["tiers"][project_key] = tier
    return conf


def approve(conf, project_key, room, on=True):
    if room not in conf["rooms"]:
        raise Refused("no room %s" % room)
    cur = set(conf["approvals"].get(project_key, []))
    cur = cur | {room} if on else cur - {room}
    if cur:
        conf["approvals"][project_key] = sorted(cur)
    else:
        conf["approvals"].pop(project_key, None)
    return conf


# ------------------------------------------------------------ folder tiers
def _rel(cfg, path):
    """Path relative to root ("." for root), or None when it is outside root.
    macOS file systems are usually case-insensitive and realpath keeps the case
    it was given, so the comparison there ignores case."""
    ap = os.path.realpath(os.path.abspath(os.path.expanduser(path)))
    root = cfg.root
    a, r = (ap.lower(), root.lower()) if sys.platform == "darwin" else (ap, root)
    if a == r:
        return "."
    if a.startswith(r.rstrip(os.sep) + os.sep):
        return ap[len(root.rstrip(os.sep)) + 1:]
    return None


def _under(rel, k):
    """True when project key `k` is `rel` or one of its ancestors."""
    return k == "." or rel == k or rel.startswith(k.rstrip("/") + "/")


def folder_tier(cfg, projects, conf, path):
    """Tier of one folder. Its own tier is the one set on it or, failing that,
    on the nearest folder above it (the default when none is). It is then
    raised to the highest tier set on any folder inside it, because a session
    started there can reach those. Tiers live in huddle.json, a human setting
    under the same lock as the gates. A linked worktree also counts its main
    checkout's tier. Fails closed: a folder outside root, which ntk knows
    nothing about, counts as the highest tier."""
    from ..model import find_project_key
    default, tiers = conf["default_tier"], conf["tiers"]
    rel = _rel(cfg, path)
    if rel is None:
        return TIERS[-1]
    case = (lambda x: x.lower()) if sys.platform == "darwin" else (lambda x: x)
    _, key = find_project_key(cfg, projects, cfg.root if rel == "." else os.path.join(cfg.root, rel))
    rels = [rel]
    wt = (projects.get(key) or {}).get("worktree_of") if key is not None else None
    if wt:
        rels.append(wt)
    found = []
    for r in rels:
        above = [k for k in tiers if _under(case(r), case(k))]
        found.append(tiers[max(above, key=lambda k: -1 if k == "." else len(k))] if above else default)
        found += [t for k, t in tiers.items()
                  if r == "." and k != "." or case(k).startswith(case(r).rstrip("/") + "/")]
    return max_tier(found, default)


def reachable_folders(cwd, extra=()):
    """The start folder plus the additionalDirectories in the .claude settings
    of the start folder and each folder above it, plus `extra` (--add-dir)."""
    out = [os.path.realpath(cwd)]
    d = os.path.realpath(cwd)
    while True:
        for name in ("settings.json", "settings.local.json"):
            s = read_json(os.path.join(d, ".claude", name), {}) or {}
            perms = s.get("permissions") if isinstance(s.get("permissions"), dict) else {}
            for a in (perms.get("additionalDirectories") or []):
                if isinstance(a, str):
                    p = os.path.realpath(os.path.join(d, os.path.expanduser(a)))
                    if p not in out:
                        out.append(p)
        up = os.path.dirname(d)
        if up == d:
            break
        d = up
    for a in extra:
        p = os.path.realpath(a)
        if p not in out:
            out.append(p)
    return out


def session_tier(cfg, projects, conf, folders):
    return max_tier([folder_tier(cfg, projects, conf, f) for f in folders], conf["default_tier"])


# --------------------------------------------------------------- decisions
def can_read(room, sess_tier, plat):
    """None when allowed, else the reason."""
    if plat["rung"] not in DIRECT_RUNGS:
        return "this platform has no direct huddle access (rung %s)" % plat["rung"]
    if rank(room["tier"]) > rank(plat["max_tier"]):
        return "room tier %s is above this platform's cap (%s)" % (room["tier"], plat["max_tier"])
    if rank(room["tier"]) > rank(sess_tier):
        return "room tier %s is above this session's tier (%s)" % (room["tier"], sess_tier)
    return None


def can_post(room, sess_tier, plat):
    if plat["rung"] not in ("direct-probation", "direct"):
        return "this platform cannot post (rung %s)" % plat["rung"]
    if rank(room["tier"]) > rank(plat["max_tier"]):
        return "room tier %s is above this platform's cap (%s)" % (room["tier"], plat["max_tier"])
    if rank(room["tier"]) < rank(sess_tier):
        return ("this session can reach %s material and the room is %s: posting would move it down. "
                "Post in a %s room, or ask the user to release a reviewed copy" % (sess_tier, room["tier"], sess_tier))
    return None


def can_post_via(room, via_name, via_plat):
    """A host session posting a result on behalf of another platform."""
    if via_plat["rung"] == "off":
        return "%s is switched off" % via_name
    if rank(room["tier"]) > rank(via_plat["max_tier"]):
        return "room tier %s is above %s's cap (%s)" % (room["tier"], via_name, via_plat["max_tier"])
    return None
