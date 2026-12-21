"""`ntk huddle ...` commands.

Commands that show only metadata (list, claims, verify, digest, gate) run anywhere.
Commands that show post bodies (read) or change the huddle (rooms, tiers,
platform gates, approvals, releasing, deciding) need a person at an interactive
terminal. An agent's shell has none, so it can't use the CLI to get around the
tier rules or approve itself. The same actions are on the ntk page, behind its
per-run token.
"""
import os
import sys
import time

from .. import model
from . import digest, policy, presence, service, store
from .policy import Refused

HUMAN_CMDS = ("read", "room", "platform", "tier", "approve", "unapprove", "release", "tombstone", "decide",
              "declassify", "accept")


def add_parser(sub):
    h = sub.add_parser("huddle", help="the agents' coordination rooms: list, claims, verify, digest; "
                                      "changes need you at a terminal (or the page)")
    hs = h.add_subparsers(dest="hcmd", required=True)
    hs.add_parser("list", help="rooms, tiers, platform gates, approvals and pending grants (no post bodies)")
    hs.add_parser("claims", help="active and expired claims")
    hs.add_parser("verify", help="check every log's hash chain")
    g = hs.add_parser("gate", help="may these paths go to a platform? JSON; exit 3 when refused (for dispatchers)")
    g.add_argument("platform")
    g.add_argument("--path", action="append", default=[], help="a path the job would read or write (repeatable)")
    d = hs.add_parser("digest", help="print today's digest; --write saves it and the shareable summary")
    d.add_argument("--write", action="store_true")
    d.add_argument("--share", action="store_true",
                   help="with --write, print only the metadata-only summary (for a chat job); prints nothing "
                        "when there is no huddle")
    r = hs.add_parser("read", help="read a room, held posts included (terminal only)")
    r.add_argument("room")
    r.add_argument("--limit", type=int, default=30)
    rm = hs.add_parser("room", help="room create <name> --tier T --purpose P | room archive <name>")
    rm.add_argument("op", choices=["create", "archive"])
    rm.add_argument("name")
    rm.add_argument("--tier", choices=list(policy.TIERS))
    rm.add_argument("--purpose", default="")
    pl = hs.add_parser("platform", help="platform <name> [--rung R] [--cap T] [--basis B] --note N")
    pl.add_argument("name")
    pl.add_argument("--rung", choices=list(policy.RUNGS))
    pl.add_argument("--cap", choices=list(policy.TIERS))
    pl.add_argument("--basis")
    pl.add_argument("--note", default="")
    t = hs.add_parser("tier", help="tier <project> public|internal|client|phi|default")
    t.add_argument("project")
    t.add_argument("tier", choices=list(policy.TIERS) + ["default"])
    for nm in ("approve", "unapprove"):
        a = hs.add_parser(nm, help="%s <project> <room>" % nm)
        a.add_argument("project")
        a.add_argument("room")
        a.add_argument("--no-apply", action="store_true")
    for nm in ("release", "tombstone"):
        a = hs.add_parser(nm, help="%s <room#n>" % nm)
        a.add_argument("item")
        a.add_argument("--note", default="")
    dc = hs.add_parser("decide", help="decide <room#n> decided|rejected")
    dc.add_argument("item")
    dc.add_argument("decision", choices=["decided", "rejected"])
    dc.add_argument("--note", default="")
    dl = hs.add_parser("declassify", help="declassify <room#n> <to-room> --body TEXT (a reviewed copy)")
    dl.add_argument("item")
    dl.add_argument("to_room")
    dl.add_argument("--body", required=True)
    dl.add_argument("--note", default="")
    ac = hs.add_parser("accept", help="re-accept a huddle.json that changed outside ntk, after reviewing it")
    ac.add_argument("--note", default="")
    return h


def is_human():
    """A person at a terminal: stdin and stdout are both TTYs."""
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except Exception:
        return False


def _confirm(what):
    """A terminal, and the native dialog where there is one (see presence.py)."""
    if not is_human():
        raise Refused("`ntk huddle %s` needs you at an interactive terminal (or use the ntk page). "
                      "Agents can't run it." % what)
    if presence.available():
        print("ntk huddle %s: confirm in the dialog..." % what)
        if not presence.confirm(what):
            raise Refused("not confirmed")
        return
    ans = input("ntk huddle %s: type yes to confirm: " % what)
    if ans.strip().lower() != "yes":
        raise Refused("not confirmed")


def _item(s):
    room, _, n = (s or "").partition("#")
    if not n.isdigit():
        raise Refused("items look like room#12")
    return room, int(n)


def _pending(cfg, conf):
    """Room grants in profiles that the user hasn't approved: {project: [rooms]}."""
    projects = model.load_projects(cfg)["projects"]
    profiles, meta = model.load_profiles(cfg)
    live = policy.live_rooms(conf)
    out = {}
    for k, e in projects.items():
        des = model.resolve(profiles, meta["default_profiles"], e, managed=lambda c: str(c).startswith("huddle:"))
        rooms = [policy.room_of(c) for c in des["connectors_on"] if policy.room_of(c) in live]
        waiting = [r for r in rooms if r not in conf["approvals"].get(k, [])]
        if waiting:
            out[k] = waiting
    return out


def _list(cfg):
    conf, problem = policy.load_config(cfg.data_dir)
    if problem:
        print("LOCKED: %s. Review huddle.json, then `ntk huddle accept`." % problem)
    rooms = conf["rooms"]
    print("Rooms:" if rooms else "No rooms yet. Create one: ntk huddle room create <name> --tier internal --purpose ...")
    for n, r in sorted(rooms.items()):
        members = sorted(k for k, v in conf["approvals"].items() if n in v)
        print("  %-20s %-8s %s%s" % (n, r["tier"], r["purpose"], "  (archived)" if r["archived"] else ""))
        if members:
            print("  %-20s          members: %s" % ("", ", ".join(members)))
    print("Platforms:")
    for n, p in policy.platforms(conf).items():
        print("  %-12s rung %-16s cap %-8s %s" % (n, p["rung"], p["max_tier"], p["basis"]))
    print("Tiers (default %s):" % conf["default_tier"])
    for k, t in sorted(conf["tiers"].items()):
        print("  %-40s %s" % (k, t))
    _list_seats(cfg, conf)
    pend = _pending(cfg, conf)
    if pend:
        print("Granted by profiles, waiting for your approval:")
        for k, rs in sorted(pend.items()):
            print("  %s: %s   (ntk huddle approve %s <room>)" % (k, ", ".join(rs), k))
    return 0


def _list_seats(cfg, conf):
    """The Antigravity app's seat in each approved folder, or why there is none."""
    from ..adapters import antigravity_seat as seat
    if policy.platform(conf, seat.PLATFORM)["rung"] not in policy.DIRECT_RUNGS or not conf["approvals"]:
        return
    print("Antigravity seats:")
    for k in sorted(conf["approvals"]):
        folder = model.abs_of(cfg, k)
        why = seat.problem(folder)
        if not why and not seat.registered(folder):
            why = "not registered; run `ntk apply`"
        print("  %-40s %s" % (k, why or "ready (%s)" % seat.seat_name(folder)))


def _claims(cfg):
    now = time.time()
    any_ = False
    for n in store.list_room_files(cfg.data_dir):
        v = service.room_view(cfg, n)
        for c in v["claims"] + v["stale_claims"]:
            any_ = True
            a = c["author"]
            print("%s#%d  %-40s %s / %s  %s" % (n, c["seq"], c.get("target"), a.get("platform"), a.get("folder"),
                                               ("until " + time.strftime("%m-%d %H:%M", time.localtime(c["expires"])))
                                               if c["expires"] > now else "EXPIRED, not released"))
    if not any_:
        print("no claims")
    return 0


def _verify(cfg):
    paths = [("config", policy.config_log_path(cfg.data_dir)), ("audit", store.audit_path(cfg.data_dir))]
    paths += [("room " + n, store.room_path(cfg.data_dir, n)) for n in store.list_room_files(cfg.data_dir)]
    bad = 0
    for label, p in paths:
        if not os.path.exists(p):
            continue
        v = store.verify(p)
        print("%-24s %5d records  %s" % (label, v["records"], ("ok " + (v["head"] or "")[:12]) if v["ok"]
                                         else "BROKEN: " + v["error"]))
        bad += 0 if v["ok"] else 1
    _, problem = policy.load_config(cfg.data_dir)
    if problem:
        print("huddle.json: %s" % problem)
        bad += 1
    return 1 if bad else 0


def _read(cfg, room, limit):
    v = service.room_view(cfg, room, include_held=True)
    for p in v["posts"][-limit:]:
        a = p["author"]
        print("--- %s#%d  %s  %s  %s / %s%s  [%s%s]" % (
            room, p["seq"], time.strftime("%Y-%m-%d %H:%M", time.localtime(p["ts"] or 0)), p["kind"],
            a.get("platform"), a.get("folder"), (" via " + a["via"]) if a.get("via") else "", p["status"],
            (": " + ", ".join(p["flags"])) if p["flags"] and p["status"] == "held" else ""))
        print(p["body"])
        if p.get("refs"):
            print("refs: " + ", ".join(p["refs"]))
        if p.get("decision") and p["kind"] == "proposal":
            print("decision: %s %s" % (p["decision"]["state"], p["decision"].get("note", "")))
    return 0


def run(args, cfg, out=print):
    c = args.hcmd
    try:
        if c == "list":
            return _list(cfg)
        if c == "claims":
            return _claims(cfg)
        if c == "verify":
            return _verify(cfg)
        if c == "gate":
            import json as _json
            r = service.gate(cfg, args.platform, args.path)
            out(_json.dumps(r, indent=2))
            return 0 if r["ok"] else 3
        if c == "digest":
            if args.write:
                if getattr(args, "share", False) and not os.path.exists(policy.config_path(cfg.data_dir)):
                    return 0
                md, share = digest.write(cfg)
                if getattr(args, "share", False):
                    with open(share) as f:
                        sys.stdout.write(f.read())
                    return 0
                out("saved %s and %s" % (md, share))
                return 0
            out(digest.build(cfg)[1])
            return 0
        if c in HUMAN_CMDS:
            label = " ".join(str(x) for x in (c, getattr(args, "op", None), getattr(args, "name", None),
                                               getattr(args, "item", None), getattr(args, "project", None),
                                               getattr(args, "room", None)) if x)
            _confirm(label)
        if c == "read":
            return _read(cfg, args.room, args.limit)
        if c == "room":
            if args.op == "create":
                if not args.tier:
                    raise Refused("room create needs --tier")
                service.human_config(cfg, "room-create", via="terminal", name=args.name, tier=args.tier,
                                     purpose=args.purpose)
                out("created room %s (%s). Grant it in a profile (connectors: %s), then approve members."
                    % (args.name, args.tier, policy.room_id(args.name)))
            else:
                service.human_config(cfg, "room-archive", via="terminal", name=args.name)
                out("archived room %s; its log stays" % args.name)
            return 0
        if c == "platform":
            service.human_config(cfg, "platform", via="terminal", name=args.name, rung=args.rung, tier=args.cap,
                                 basis=args.basis, note=args.note)
            conf, _ = policy.load_config(cfg.data_dir)
            p = policy.platform(conf, args.name)
            out("%s: rung %s, cap %s. Run `ntk apply --all` to update registrations." % (args.name, p["rung"],
                                                                                         p["max_tier"]))
            return 0
        if c == "tier":
            service.human_config(cfg, "tier", via="terminal", project=args.project, tier=args.tier)
            out("%s: tier %s" % (args.project, args.tier))
            return 0
        if c in ("approve", "unapprove"):
            service.human_config(cfg, c, via="terminal", project=args.project, room=args.room)
            out("%sd %s in room %s" % (c, args.project, args.room))
            if not args.no_apply:
                from ..engine import do_apply
                return do_apply(cfg, args.project)
            return 0
        if c in ("release", "tombstone"):
            room, n = _item(args.item)
            (service.human_release if c == "release" else service.human_tombstone)(cfg, room, n, args.note,
                                                                                   via="terminal")
            out("%s %s#%d" % ("released" if c == "release" else "removed", room, n))
            return 0
        if c == "decide":
            room, n = _item(args.item)
            service.human_decide(cfg, room, n, args.decision, args.note, via="terminal")
            out("%s#%d: %s" % (room, n, args.decision))
            return 0
        if c == "declassify":
            room, n = _item(args.item)
            service.human_declassify(cfg, room, n, args.to_room, args.body, args.note, via="terminal")
            out("posted a reviewed copy of %s#%d in %s" % (room, n, args.to_room))
            return 0
        if c == "accept":
            service.human_config(cfg, "accept", via="terminal", note=args.note)
            out("huddle.json accepted as it is now")
            return 0
    except Refused as e:
        sys.stderr.write("ntk huddle: %s\n" % e)
        return 2
    return 1
