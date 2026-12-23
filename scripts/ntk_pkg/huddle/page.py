"""The ntk page's Huddle tab: its state and its human actions.

Every action needs the page's token (checked by the server) and a click in a
native dialog (presence.confirm). Where no dialog is available the page refuses
and points to the terminal.

The page shows post bodies, held ones included, because releasing needs them.
It is a local console for you. A local process could read the same files
directly (see docs/huddle-identity.md).
"""
from .. import model
from . import cli as huddle_cli
from . import policy, presence, service, store
from .policy import Refused

RECENT = 15


def state(cfg):
    conf, problem = policy.load_config(cfg.data_dir)
    rooms = []
    for n, r in sorted(conf["rooms"].items()):
        v = service.room_view(cfg, n, include_held=True)
        ver = store.verify(store.room_path(cfg.data_dir, n))
        rooms.append({"name": n, "tier": r["tier"], "purpose": r["purpose"], "archived": r["archived"],
                      "members": sorted(k for k, a in conf["approvals"].items() if n in a),
                      "held": [p for p in v["posts"] if p["status"] == "held"],
                      "proposals": [p for p in v["posts"] if p["kind"] == "proposal"
                                    and (p.get("decision") or {}).get("state") == "open" and p["status"] != "held"],
                      "claims": v["claims"], "stale_claims": v["stale_claims"],
                      "recent": [p for p in v["posts"] if p["status"] != "held"][-RECENT:],
                      "log_ok": ver["ok"], "log_error": ver["error"], "count": v["count"]})
    projects = sorted(model.load_projects(cfg)["projects"])
    return {"problem": problem, "rooms": rooms, "platforms": policy.platforms(conf), "tiers": conf["tiers"],
            "default_tier": conf["default_tier"], "pending": huddle_cli._pending(cfg, conf), "projects": projects,
            "tier_names": list(policy.TIERS), "rungs": list(policy.RUNGS), "dialog": presence.available(),
            "room_tiers": list(policy.TIERS[:policy.TIERS.index(policy.PHASE1_MAX_ROOM_TIER) + 1])}


def _describe(b):
    a = b.get("action")
    if a == "room-create":
        return "create room %s (%s)" % (b.get("name"), b.get("tier")), b.get("purpose") or ""
    if a == "platform":
        bits = ["rung " + b["rung"]] if b.get("rung") else []
        bits += ["cap " + b["tier"]] if b.get("tier") else []
        return "set %s: %s" % (b.get("name"), ", ".join(bits) or "basis"), b.get("note") or ""
    if a in ("approve", "unapprove"):
        return "%s %s in room %s" % (a, b.get("project"), b.get("room")), ""
    if a == "tier":
        return "set tier of %s to %s" % (b.get("project"), b.get("tier")), ""
    if a in ("release", "tombstone", "decided", "rejected"):
        return "%s %s#%s" % ({"tombstone": "remove"}.get(a, a), b.get("room"), b.get("seq")), b.get("note") or ""
    if a == "declassify":
        return "post a reviewed copy of %s#%s in %s" % (b.get("room"), b.get("seq"), b.get("to_room")), \
            (b.get("body") or "")[:400]
    return "%s" % a, b.get("note") or ""


def act(cfg, b, msgs):
    """One human action from the page. -> rc."""
    a = b.get("action")
    s = lambda k: b.get(k) if isinstance(b.get(k), str) else None
    what, detail = _describe(b)
    if not presence.available():
        raise Refused("no confirmation dialog on this machine; run `ntk huddle ...` at a terminal instead")
    if not presence.confirm(what, detail):
        raise Refused("not confirmed in the dialog")
    if a in ("room-create", "room-archive"):
        service.human_config(cfg, a, name=s("name"), tier=s("tier"), purpose=s("purpose") or "")
    elif a == "platform":
        service.human_config(cfg, "platform", name=s("name"), rung=s("rung"), tier=s("tier"), basis=s("basis"),
                             note=s("note") or "")
    elif a == "tier":
        service.human_config(cfg, "tier", project=s("project"), tier=s("tier"))
    elif a in ("approve", "unapprove"):
        service.human_config(cfg, a, project=s("project"), room=s("room"))
        from ..engine import do_apply
        return do_apply(cfg, s("project"), out=msgs.append)
    elif a == "accept":
        service.human_config(cfg, "accept", note=s("note") or "")
    elif a in ("release", "tombstone"):
        (service.human_release if a == "release" else service.human_tombstone)(cfg, s("room"), int(b["seq"]),
                                                                               s("note") or "")
    elif a in ("decided", "rejected"):
        service.human_decide(cfg, s("room"), int(b["seq"]), a, s("note") or "")
    elif a == "declassify":
        service.human_declassify(cfg, s("room"), int(b["seq"]), s("to_room"), s("body") or "", s("note") or "")
    else:
        raise Refused("unknown action")
    msgs.append("done: " + what)
    return 0
