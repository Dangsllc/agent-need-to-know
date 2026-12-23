"""Command line: argparse and subcommand dispatch."""
import argparse
import json
import os
import sys

from . import adapters, history, model
from .config import config_path, load_config
from .engine import (L, account_wide_decide, set_account_wide_policy, undo_change, apply_all, check_path, context_default, do_apply,
                     do_attach, do_inline, profile_default, profile_delete, profile_edit, profile_new, prune, render_table,
                     scan, set_context_window, snapshot)
from .lifecycle import (capability_adopt, capability_ignore, capability_retire, list_caps,
                        show_inbox)
from .model import SchemaTooNew
from .server import serve


# ----------------------------------------------------------------------- cli
def need_config():
    cfg = load_config()
    if cfg is None:
        sys.exit("ntk: no config at %s. Create it with {\"root\": \"~/code\", \"data_dir\": \"~/code/_ntk\"}." % config_path())
    return cfg


def build_parser():
    ap = argparse.ArgumentParser(prog="ntk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("--json", action="store_true")
    s.add_argument("--fresh", action="store_true")
    s.add_argument("-v", "--verbose", action="store_true", help="list drift items, inline exceptions, missing hints")
    c = sub.add_parser("check")
    c.add_argument("path", nargs="?", default=None, help="folder to check (default: the current directory)")
    c.add_argument("--hook", action="store_true")
    c.add_argument("--format", choices=["claude", "antigravity"], default="claude",
                   help="hook output format (default: claude)")
    a = sub.add_parser("apply", help="reconcile one project, or --all")
    a.add_argument("relpath", nargs="?")
    a.add_argument("--all", action="store_true")
    a.add_argument("--dry-run", action="store_true")
    pr = sub.add_parser("prune", help="forget folders that no longer exist (projects.json and each tool's state)")
    pr.add_argument("--dry-run", action="store_true")
    pr.add_argument("--force", action="store_true", help="also prune a tool's state while its app is open")
    for nm in ("attach", "detach"):
        t = sub.add_parser(nm)
        t.add_argument("relpath")
        t.add_argument("profile")
        t.add_argument("--no-apply", action="store_true")
    p = sub.add_parser("profile", help="profile <name> add|remove plugin|connector <id>")
    p.add_argument("name")
    p.add_argument("op", choices=["add", "remove", "deny", "undeny"])
    p.add_argument("kind", choices=["plugin", "connector"])
    p.add_argument("ident")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-apply", action="store_true")
    pdf = sub.add_parser("profile-default", help="profile-default add|remove <name>")
    pdf.add_argument("op", choices=["add", "remove"])
    pdf.add_argument("name")
    pdf.add_argument("--dry-run", action="store_true")
    pdf.add_argument("--no-apply", action="store_true")
    sub.add_parser("inbox", help="list new and gone capabilities")
    cp = sub.add_parser("capability", help="adopt|ignore|retire|list")
    csub = cp.add_subparsers(dest="capcmd", required=True)
    ca = csub.add_parser("adopt")
    ca.add_argument("ident")
    ca.add_argument("--profiles", required=True, help="comma-separated profile names")
    ca.add_argument("--dry-run", action="store_true")
    ci = csub.add_parser("ignore")
    ci.add_argument("ident")
    cr = csub.add_parser("retire")
    cr.add_argument("ident")
    cr.add_argument("--dry-run", action="store_true")
    cl = csub.add_parser("list")
    cl.add_argument("--status", choices=["new", "active", "ignored", "retired", "gone"])
    pn = sub.add_parser("profile-new")
    pn.add_argument("name")
    pn.add_argument("--description", default="")
    pn.add_argument("--group", default="")
    pn.add_argument("--from-project")
    pd = sub.add_parser("profile-delete")
    pd.add_argument("name")
    i = sub.add_parser("inline", help="inline <path> plugin|connector <id> on|off|clear")
    i.add_argument("relpath")
    i.add_argument("kind", choices=["plugin", "connector"])
    i.add_argument("ident")
    i.add_argument("value", choices=["on", "off", "clear"])
    i.add_argument("--no-apply", action="store_true")
    cx = sub.add_parser("context", help="context <path> auto|default|<tokens>, or context --default auto|off|<tokens>")
    cx.add_argument("relpath", nargs="?", help="project; omit with --default")
    cx.add_argument("value", nargs="?", help="auto, default (follow the default), or tokens such as 400k, 1m, 200000")
    cx.add_argument("--default", dest="set_default", metavar="VALUE",
                    help="the window of every project without its own: auto, off, or tokens")
    cx.add_argument("--dry-run", action="store_true")
    cx.add_argument("--no-apply", action="store_true")
    sub.add_parser("snapshot")
    sub.add_parser("config-path", help="print where ntk reads (or would create) config.json")
    aw = sub.add_parser("account-wide", help="decide about a plugin switched on for the whole account")
    aw.add_argument("ident")
    aw.add_argument("choice", choices=["project-only", "everywhere"])
    aw.add_argument("--dry-run", action="store_true")
    po = sub.add_parser("policy", help="policy account-wide ask|contain|allow")
    po.add_argument("which", choices=["account-wide"])
    po.add_argument("value", choices=["ask", "contain", "allow"])
    hp = sub.add_parser("history", help="list recorded changes, newest first")
    hp.add_argument("-v", "--verbose", action="store_true", help="show the change-log lines of each")
    u = sub.add_parser("undo", help="undo the last change (or go back to before <id>), then re-apply")
    u.add_argument("id", nargs="?")
    u.add_argument("--only", action="store_true", help="undo just that change, keeping later ones")
    u.add_argument("--dry-run", action="store_true")
    from .huddle import cli as huddle_cli
    huddle_cli.add_parser(sub)
    sub.add_parser("huddle-mcp", help="the huddle's MCP server (started by the agent tool, not by hand)")
    sub.add_parser("huddle-claimcheck", help="PreToolUse hook: warn when an edit targets a path another session claimed")
    sub.add_parser("antigravity-pretool", help="Antigravity PreToolUse hook: enforce project MCP/CLI grants and huddle guards")
    v = sub.add_parser("serve")
    v.add_argument("--port", type=int, default=8765)
    v.add_argument("--no-open", action="store_true")
    return ap


# commands that only read: a data file from a newer ntk is a warning, not an error
READ_ONLY = ("scan", "inbox", "snapshot", "serve", "history")


def main(argv=None):
    ap = build_parser()
    args = ap.parse_args(argv)

    if args.cmd == "config-path":
        print(config_path())
        return 0
    if args.cmd == "huddle-claimcheck":
        try:
            _claimcheck()
        except Exception:
            pass
        return 0
    if args.cmd == "huddle-mcp":
        from .huddle import mcp_server
        return mcp_server.serve()
    if args.cmd == "antigravity-pretool":
        try:
            from . import antigravity_hooks
            print(antigravity_hooks.pretool(sys.stdin.read()))
        except Exception:
            print("{}")
        return 0
    if args.cmd == "check":
        if args.hook and args.format == "antigravity":
            try:
                from . import antigravity_hooks
                print(antigravity_hooks.session_start(sys.stdin.read()))
            except Exception:
                print("{}")
            return 0
        try:
            check_path(args.path or os.getcwd(), args.hook)
        except Exception:
            pass
        if not args.hook:
            _warn()
        return 0
    try:
        rc = _dispatch(ap, args)
    except SchemaTooNew as e:
        sys.stderr.write("ntk: refusing to write: %s\n" % e)
        return 3
    if args.cmd in READ_ONLY or args.cmd == "capability":
        _warn()
    return rc


def _claimcheck():
    """PreToolUse hook for Edit/Write/NotebookEdit: warns, never blocks. Silent
    with no huddle, no claims, or no conflict. File-only."""
    cfg = load_config()
    if cfg is None:
        return
    from .huddle import policy as hpolicy
    if not os.path.exists(hpolicy.config_path(cfg.data_dir)):
        return
    data = json.loads(sys.stdin.read() or "{}")
    ti = data.get("tool_input") or {}
    fp = ti.get("file_path") or ti.get("notebook_path")
    folder = data.get("cwd") or os.getcwd()
    from .huddle import service
    hits = service.claim_conflicts(cfg, folder, data.get("session_id"), fp)
    if hits:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext":
              "huddle: this file is inside a path another session has claimed (%s). Coordinate in the room "
              "before editing, or tell the user." % "; ".join(hits[:3])}}))


def _warn():
    for w in model.WARNINGS:
        sys.stderr.write("ntk: warning: %s\n" % w)


def _dispatch(ap, args):
    cfg = need_config()
    if args.cmd == "huddle":  # its own logs and huddle.json; never part of ntk history/undo
        from .huddle import cli as huddle_cli
        return huddle_cli.run(args, cfg)
    if args.cmd not in READ_ONLY and not (args.cmd == "capability" and args.capcmd == "list"):
        model.assert_writable(cfg)
    if args.cmd == "history":
        es = history.entries(cfg)
        if not es:
            print("no recorded changes yet")
        for e in es:
            flag = " (undone)" if e.get("undone") else ""
            print("%s  %s  %s%s" % (e["id"], e["time"][:16].replace("T", " "), e["label"], flag))
            if args.verbose:
                for l in e.get("log") or []:
                    print("      %s  %s  %s" % (l["where"], l["item"], l["change"]))
        return 0
    if args.cmd == "undo":
        if args.only and not args.id:
            ap.error("undo --only needs an id (see `ntk history`)")
        return undo_change(cfg, args.id, only=args.only, dry=args.dry_run)
    if args.cmd in READ_ONLY or getattr(args, "dry_run", False) \
            or (args.cmd == "capability" and args.capcmd == "list"):
        return _run(ap, args, cfg)
    with history.recording(cfg, _label(args)):
        return _run(ap, args, cfg)


def _label(args):
    """A short description of a command for `ntk history`."""
    skip = {"cmd", "capcmd", "no_apply", "dry_run", "func"}
    parts = [args.cmd] + ([args.capcmd] if getattr(args, "capcmd", None) else [])
    for k, v in vars(args).items():
        if k not in skip and v not in (None, False, "") and not k.startswith("_"):
            parts.append(str(v))
    return " ".join(parts)


def _run(ap, args, cfg):
    if args.cmd == "scan":
        st = scan(cfg, fresh=args.fresh)
        if args.json:
            print(json.dumps(st, indent=2))
            return 0
        print("%s: %s (%s)  root: %s" % (L("account_short").capitalize(), st["org"]["name"] or "unknown", st["org"]["id8"] or "-", st["root"]))
        print(render_table(st))
        print("\n" + "  ".join("%s=%d" % kv for kv in st["counts"].items() if kv[1]))
        if args.verbose:
            for p in st["projects"]:
                for d in p["drift"]:
                    print("  %s: drift: %s" % (p["path"], d))
                for it in p["inline_items"]:
                    print("  %s: inline %s %s %s" % (p["path"], it["kind"], it["id"], it["value"]))
                for i, h in p["missing_hints"].items():
                    print("  %s: missing %s: %s" % (p["path"], i, h))
                if p.get("error"):
                    print("  %s: error: %s" % (p["path"], p["error"]))
        for c in st["capabilities"]:
            if c["status"] == "retired" and c["seen_now"]:
                print("  retired but seen again: %s %s" % (c["kind"], c["id"]))
        for m in st["missing"]:
            print("missing: %s in %s: %s" % (m["id"], ", ".join(m["projects"]), m["hint"]))
        GLOBAL_MSG = {"needs-on": "is off; profiles want it on (`ntk apply --all` sets it)",
                      "needs-off": "is on; no profile grants it (`ntk apply --all` sets it)",
                      "split": "profiles disagree (wanted in %d project(s), not in %d); it is one switch for "
                               "every project, so put it in a default profile or in none",
                      "unavailable": "is wanted but this version of %s doesn't offer it right now" % L("product")}
        AW_MSG = {"pending": "is on for the whole account, not just where profiles grant it (%d of %d projects); "
                             "decide: `ntk account-wide %s project-only` or `... everywhere`",
                  "will-contain": "is on for the whole account; the contain policy makes it project-only on the next "
                                  "`ntk apply --all` (%d of %d projects grant it) %s",
                  "allowed": "is on for the whole account (allowed by policy; %d of %d projects grant it) %s"}
        for a in st.get("account_wide", []):
            n = len(a["wanted_by"])
            print("account-wide: %s %s" % (a["id"], AW_MSG[a["status"]] % (n, n + len(a["not_wanted_by"]),
                                                                       a["id"] if a["status"] == "pending" else "")))
        for g in st.get("globals", []):
            if args.verbose or g["status"] != "ok":
                msg = GLOBAL_MSG.get(g["status"], "%s, as profiles want" % ("on" if g["enabled"] else "off"))
                if g["status"] == "split":
                    msg = msg % (len(g["wanted_by"]), len(g["not_wanted_by"]))
                print("global: %s %s" % (g["id"], msg))
        cx = st.get("context") or {}
        if cx.get("env"):
            print("context: CLAUDE_CODE_AUTO_COMPACT_WINDOW=%s is set; where sessions inherit it, it overrides "
                  "every project's context window" % cx["env"])
        if cx.get("auto_overridden_by"):
            print("context: projects set to auto still use %s saved by /autocompact; set a token count in ntk "
                  "to override it, or remove those values from modelSettings"
                  % ", ".join("%s=%s" % kv for kv in sorted(cx["auto_overridden_by"].items())))
        for n in st.get("notes", []):
            print("note: " + n)
        prim = adapters.primary().name
        for tool, entries in (st.get("stale_by") or {prim: st["stale"]}).items():
            for k in entries:
                if tool == prim:
                    print("stale %s entry (folder gone): %s" % (L("state_file"), k))
                else:
                    print("stale entry (folder gone): %s" % k)
        return 0
    if args.cmd == "apply":
        if args.all:
            return apply_all(cfg, dry=args.dry_run)
        if not args.relpath:
            ap.error("apply needs a path or --all")
        return do_apply(cfg, args.relpath, dry=args.dry_run)
    if args.cmd == "prune":
        return prune(cfg, dry=args.dry_run, force=args.force)
    if args.cmd in ("attach", "detach"):
        return do_attach(cfg, args.relpath, args.profile, apply=not args.no_apply, attach=args.cmd == "attach")
    if args.cmd == "profile":
        return profile_edit(cfg, args.name, args.op, args.kind, args.ident, dry=args.dry_run, apply=not args.no_apply)[0]
    if args.cmd == "profile-default":
        return profile_default(cfg, args.op, args.name, dry=args.dry_run, apply=not args.no_apply)[0]
    if args.cmd == "inbox":
        return show_inbox(cfg)
    if args.cmd == "capability":
        if args.capcmd == "adopt":
            return capability_adopt(cfg, args.ident, [x for x in args.profiles.split(",") if x], dry=args.dry_run)[0]
        if args.capcmd == "ignore":
            return capability_ignore(cfg, args.ident)
        if args.capcmd == "retire":
            return capability_retire(cfg, args.ident, dry=args.dry_run)[0]
        return list_caps(cfg, args.status)
    if args.cmd == "profile-new":
        return profile_new(cfg, args.name, args.description, args.group, args.from_project)
    if args.cmd == "profile-delete":
        return profile_delete(cfg, args.name)
    if args.cmd == "account-wide":
        return account_wide_decide(cfg, args.ident, args.choice, dry=args.dry_run)
    if args.cmd == "policy":
        return set_account_wide_policy(cfg, args.value)
    if args.cmd == "inline":
        return do_inline(cfg, args.relpath, args.kind, args.ident, args.value, apply=not args.no_apply)
    if args.cmd == "context":
        if args.set_default is not None:
            if args.relpath or args.value:
                ap.error("context --default takes no path")
            return context_default(cfg, args.set_default, dry=args.dry_run, apply=not args.no_apply)[0]
        if not args.relpath or not args.value:
            ap.error("context needs <path> <value>, or --default <value>")
        if args.dry_run:
            ap.error("--dry-run is for --default; a project's own window shows in `ntk apply <path> --dry-run`")
        return set_context_window(cfg, args.relpath, args.value, apply=not args.no_apply)
    if args.cmd == "snapshot":
        snapshot(cfg)
        print("saved %s and %s" % (os.path.join(cfg.data_dir, "CONSOLE.md"), os.path.join(cfg.data_dir, "CONSOLE.html")))
        return 0
    if args.cmd == "serve":
        serve(cfg, args.port, not args.no_open)
        return 0


if __name__ == "__main__":
    try:
        sys.exit(main() or 0)
    except SystemExit:
        raise
    except Exception as e:
        if len(sys.argv) > 1 and sys.argv[1] == "check":
            sys.exit(0)
        raise
