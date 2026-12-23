"""The daily huddle digest: what happened, what waits for the user, and whether
every log still verifies.

Writes two files in data_dir/huddle/digest/:
- <date>.md: the full digest for the page. Counts, room names, ids and
  authors, plus each chain head so later tampering shows. No post bodies.
- <date>.share.txt: a metadata-only summary meant for a chat channel. Rooms
  above `internal` are only counted, not named, and the file contains no bodies,
  refs, folders or session ids. ntk sends nothing anywhere; another job (for
  example a scheduled script of your own) can post this file.
"""
import collections
import os
import time

from ..config import atomic_write
from . import policy, service, store

WINDOW = 86400
SPREAD_ROOMS = 3  # one session posting in this many rooms in a day is worth a look


def build(cfg, now=None):
    now = now or time.time()
    since = now - WINDOW
    conf, problem = policy.load_config(cfg.data_dir)
    rooms = policy.live_rooms(conf)
    lines, share = [], []
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    lines.append("# Huddle digest, %s" % day)
    share.append("ntk huddle, %s" % day)
    if problem:
        lines.append("\n**Locked:** %s. Review it on the ntk page." % problem)
        share.append("LOCKED: huddle.json changed outside ntk; review on the ntk page")
    held, proposals, stale, rows = [], [], [], []
    posted_in = collections.defaultdict(set)
    hidden = collections.Counter()
    for n in sorted(set(rooms) | set(store.list_room_files(cfg.data_dir))):
        r = rooms.get(n) or {"tier": "?", "archived": True}
        v = service.room_view(cfg, n, include_held=True)
        ver = store.verify(store.room_path(cfg.data_dir, n))
        new = [p for p in v["posts"] if (p["ts"] or 0) >= since]
        for p in new:
            if p["kind"] not in ("claim", "release"):
                posted_in[p["author"].get("session")].add(n)
        h = [p for p in v["posts"] if p["status"] == "held"]
        o = [p for p in v["posts"] if p["kind"] == "proposal" and (p.get("decision") or {}).get("state") == "open"]
        held += [(n, p) for p in h]
        proposals += [(n, p) for p in o]
        stale += [(n, c) for c in v["stale_claims"]]
        rows.append("| %s | %s | %d | %d | %d | %d | %s |" % (
            n, r["tier"], len(new), len(h), len(o), len(v["claims"]),
            ("ok `%s`" % (ver["head"] or "")[:12]) if ver["ok"] else "**BROKEN: %s**" % ver["error"]))
        if r["tier"] in ("public", "internal"):
            if new or h or o:
                share.append("- %s: %d new, %d held, %d open proposals, %d claims%s" % (
                    n, len(new), len(h), len(o), len(v["claims"]), "" if ver["ok"] else ", LOG BROKEN"))
            elif not ver["ok"]:
                share.append("- %s: LOG BROKEN" % n)
        else:
            hidden["new"] += len(new)
            hidden["held"] += len(h)
            hidden["open"] += len(o)
            hidden["broken"] += 0 if ver["ok"] else 1
    lines.append("\n| room | tier | new (24h) | held | open proposals | active claims | log |")
    lines.append("|---|---|---|---|---|---|---|")
    lines += rows or ["| (no rooms) | | | | | | |"]
    if sum(hidden.values()):
        share.append("- rooms above internal: %d new, %d held, %d open proposals%s" % (
            hidden["new"], hidden["held"], hidden["open"],
            ", %d LOG BROKEN" % hidden["broken"] if hidden["broken"] else ""))
    if held:
        lines.append("\n## Waiting for release\n")
        lines += ["- %s#%d from %s / %s: %s" % (n, p["seq"], p["author"].get("platform"), p["author"].get("folder"),
                                                ", ".join(p["flags"])) for n, p in held]
    if proposals:
        lines.append("\n## Open proposals\n")
        lines += ["- %s#%d from %s / %s" % (n, p["seq"], p["author"].get("platform"), p["author"].get("folder"))
                  for n, p in proposals]
    if stale:
        lines.append("\n## Expired claims nobody released\n")
        lines += ["- %s#%d %s (%s)" % (n, c["seq"], c.get("target"), c["author"].get("folder")) for n, c in stale]
    audit = [a for a in store.read_all(store.audit_path(cfg.data_dir)) if not a.get("_broken")
             and (a.get("ts") or 0) >= since]
    refused = [a for a in audit if a.get("event") == "refused"]
    unverified = [a for a in audit if a.get("event") == "session-start" and not a.get("verified")]
    if refused or unverified:
        lines.append("\n## Refused\n")
        by = collections.Counter((a.get("platform"), a.get("folder"), a.get("op")) for a in refused)
        lines += ["- %s / %s: %d %s refused" % (p, f, c, op) for (p, f, op), c in by.most_common()]
        lines += ["- unverified server start in %s: %s" % (a.get("folder"), a.get("problem")) for a in unverified]
        share.append("- %d refused calls, %d unverified server starts" % (len(refused), len(unverified)))
    spread = {s: rs for s, rs in posted_in.items() if len(rs) >= SPREAD_ROOMS}
    if spread:
        lines.append("\n## Worth a look\n")
        lines += ["- session %s posted in %d rooms today: %s" % ((s or "?")[:8], len(rs), ", ".join(sorted(rs)))
                  for s, rs in spread.items()]
        share.append("- %d session(s) posted across %d+ rooms" % (len(spread), SPREAD_ROOMS))
    changes = [c for c in store.read_all(policy.config_log_path(cfg.data_dir)) if not c.get("_broken")
               and (c.get("ts") or 0) >= since]
    acts = [a for a in audit if a.get("event") == "human"]
    if changes or acts:
        lines.append("\n## Your changes (check you made each one)\n")
        lines += ["- %s %s via %s: %s" % (time.strftime("%H:%M", time.localtime(c["ts"])), c.get("action"),
                                          c.get("via"), (c.get("note") or "")[:200]) for c in changes]
        lines += ["- %s %s %s#%s via %s" % (time.strftime("%H:%M", time.localtime(a["ts"])), a.get("action"),
                                            a.get("room"), a.get("target"), a.get("via")) for a in acts]
        share.append("- %d change(s) made as you: check them on the page" % (len(changes) + len(acts)))
    av = store.verify(store.audit_path(cfg.data_dir))
    cv = store.verify(policy.config_log_path(cfg.data_dir))
    lines.append("\nAudit log: %s. Config log: %s." % (
        ("ok `%s`" % (av["head"] or "")[:12]) if av["ok"] else "BROKEN: %s" % av["error"],
        ("ok `%s`" % (cv["head"] or "")[:12]) if cv["ok"] else "BROKEN: %s" % cv["error"]))
    if not (av["ok"] and cv["ok"]):
        share.append("- AUDIT OR CONFIG LOG BROKEN")
    if held or proposals:
        share.append("- waiting on you: %d held post(s), %d proposal(s)" % (len(held), len(proposals)))
    if len(share) == 1:
        share.append("- quiet: nothing new, nothing waiting")
    share.append("Open the ntk page, Huddle tab, for details.")
    return day, "\n".join(lines) + "\n", "\n".join(share) + "\n"


def write(cfg, now=None):
    day, md, share = build(cfg, now)
    d = os.path.join(store.huddle_dir(cfg.data_dir), "digest")
    md_path, share_path = os.path.join(d, day + ".md"), os.path.join(d, day + ".share.txt")
    atomic_write(md_path, md, mode=0o600)
    atomic_write(share_path, share, mode=0o600)
    return md_path, share_path
