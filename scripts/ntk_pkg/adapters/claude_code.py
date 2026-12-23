"""Claude Code adapter: every `claude` CLI call, every read or write of Claude's own
files (~/.claude.json, settings files, org-sync manifests), the install rules and
the missing-plugin hints. Python standard library only."""
import datetime
import glob
import json
import os
import re
import subprocess

from ..config import atomic_write, env, log_change, read_json
from ..model import PREFIX, _uniq, abs_of, fmt_window, foreign_tool, norm_conn
from .base import Adapter


# this plugin's own name, and its working name before the public release
SELF_NAMES = ("agent-need-to-know", "devconsole")


def claude_json_path():
    return env("CLAUDE_JSON") or os.path.expanduser("~/.claude.json")



def claude_home():
    return env("CLAUDE_HOME") or os.path.expanduser("~/.claude")


def user_settings_path():
    return env("USER_SETTINGS") or os.path.join(claude_home(), "settings.json")



# ------------------------------------------------------------- claude state
def load_claude_json():
    d = read_json(claude_json_path(), {})
    return d if isinstance(d, dict) else {}


def project_entry_key(cj, abspath):
    projs = cj.get("projects") or {}
    for k in _uniq([abspath, os.path.realpath(abspath)]):
        if k in projs:
            return k
    return abspath


def actual_connectors_off(cj, abspath):
    projs = cj.get("projects") or {}
    e = projs.get(project_entry_key(cj, abspath)) or {}
    return [norm_conn(x) for x in e.get("disabledMcpServers", []) or [] if x.startswith(PREFIX)]


def local_mcp_server(cj, abspath, name):
    """A local-scope MCP server registered for one project (projects[abs].mcpServers), or None."""
    e = (cj.get("projects") or {}).get(project_entry_key(cj, abspath)) or {}
    s = (e.get("mcpServers") or {}).get(name)
    return s if isinstance(s, dict) else None


def mcp_add_local(abspath, name, command, args, envs, out):
    """`claude mcp add <name> --scope local -e K=V ... -- <command> <args...>` in the project. -> rc."""
    cmd = ["claude", "mcp", "add", name, "--scope", "local"]
    for k, v in sorted(envs.items()):
        cmd += ["-e", "%s=%s" % (k, v)]
    cmd += ["--", command] + list(args)
    try:
        r = run(cmd, abspath, 60)
    except Exception as e:  # noqa: BLE001
        out("FAILED claude mcp add %s: %s" % (name, e))
        return 1
    if r.returncode != 0:
        out("FAILED claude mcp add %s: %s" % (name, (r.stderr or r.stdout).strip()[:200]))
    return r.returncode


def mcp_remove_local(abspath, name, out):
    try:
        r = run(["claude", "mcp", "remove", name, "--scope", "local"], abspath, 60)
    except Exception as e:  # noqa: BLE001
        out("FAILED claude mcp remove %s: %s" % (name, e))
        return 1
    if r.returncode != 0:
        out("FAILED claude mcp remove %s: %s" % (name, (r.stderr or r.stdout).strip()[:200]))
    return r.returncode


def _is_self(pid):
    """ntk manages the others; it is always on and never counts as drift."""
    return str(pid).split("@")[0] in SELF_NAMES


def file_enabled_plugins(abspath):
    """enabledPlugins merged: user settings, project settings, project local."""
    merged = {}
    for p in (user_settings_path(),
              os.path.join(abspath, ".claude", "settings.json"),
              os.path.join(abspath, ".claude", "settings.local.json")):
        d = read_json(p, {}) or {}
        ep = d.get("enabledPlugins") if isinstance(d, dict) else None
        if isinstance(ep, dict):
            for k, v in ep.items():
                if not _is_self(k):
                    merged[k] = bool(v)
    return merged


def run(cmd, cwd, timeout=60):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)


def fetch_plugin_list(abspath):
    try:
        r = run(["claude", "plugin", "list", "--json"], abspath, 60)
        if r.returncode != 0:
            return None
        data = json.loads(r.stdout)
        out = {}
        for e in data if isinstance(data, list) else []:
            i = e.get("id")
            if not i:
                continue
            cur = out.setdefault(i, {"id": i, "enabled": False, "scope": e.get("scope")})
            cur["enabled"] = cur["enabled"] or bool(e.get("enabled"))
        return list(out.values())
    except Exception:
        return None


def fetch_connectors(root):
    try:
        r = run(["claude", "mcp", "list"], root, 120)
    except Exception:
        return None
    names = []
    for line in r.stdout.splitlines():
        m = re.match(r"^(claude\.ai .+?):\s+https?://", line)
        if m:
            names.append(norm_conn(m.group(1)))
    return names



def orgs_info():
    cj = load_claude_json()
    acct = cj.get("oauthAccount") or {}
    cur = acct.get("organizationUuid") or ""
    orgs, descs = {}, {}
    for mf in glob.glob(os.path.join(claude_home(), "plugins", "synced", "*_*", "manifest.json")):
        d = os.path.dirname(mf)
        org = os.path.basename(d).split("_", 1)[0]
        m = read_json(mf, {}) or {}
        names = orgs.setdefault(org, set())
        for p in m.get("plugins", []) or []:
            n = p.get("name")
            if not n:
                continue
            pj = read_json(os.path.join(d, n, ".claude-plugin", "plugin.json"), {}) or {}
            names.add(pj.get("name") or n)
            if pj.get("description"):
                descs.setdefault(pj.get("name") or n, pj["description"])
    return {
        "descriptions": descs,
        "name": acct.get("organizationName") or "",
        "id8": cur[:8],
        "orgs": [{"id8": o[:8], "current": o == cur, "plugins": sorted(n)} for o, n in sorted(orgs.items())],
    }



def installable(pid):
    """Marketplace plugins (official, the Anthropic plugin directory, any added
    marketplace) install per project. Synced plugins come only from a claude.ai
    account, so they can't be installed from here."""
    return "@" in pid and not pid.endswith("@synced")


def missing_hint(pid, oi):
    nm = pid.split("@")[0]
    if installable(pid):
        return "not installed — Apply installs it"
    if pid.endswith("@synced"):
        have = [o["id8"] for o in (oi or {}).get("orgs", []) if not o["current"] and nm in o["plugins"]]
        if have:
            return ("add %s to this claude.ai account (claude.ai → Customize → plugins); "
                    "available on org %s" % (nm, ", ".join(have)))
        return "not synced to any claude.ai account here"
    return "not installed"



def is_global(pid):
    """Claude Code's built-in plugins (`<name>@builtin`) ship inside Claude Code.
    `claude plugin enable|disable --scope local` on one of them writes the user
    settings, so the switch is shared by every project; they also come and go
    with Claude Code's own availability checks and can't be installed."""
    return pid.endswith("@builtin")


def account_wide():
    """Non-built-in plugins switched on in the user settings: on in every project."""
    s = read_json(user_settings_path(), {}) or {}
    ep = s.get("enabledPlugins") if isinstance(s.get("enabledPlugins"), dict) else {}
    return sorted(i for i, v in ep.items() if v is True and not is_global(i) and not _is_self(i))


def set_global(pid, on, out):
    cmd = ["claude", "plugin", "enable" if on else "disable", pid, "--scope", "user"]
    r = run(cmd, os.path.expanduser("~"), 60)
    if r.returncode != 0:
        out("FAILED %s: %s" % (" ".join(cmd), (r.stderr or r.stdout or "").strip()[:300]))
        return 1
    return 0


def plan_for(row, only=None):
    """Actions that make actual match desired for one evaluated row."""
    acts = []
    for p in row["plugins"]:
        if only and only != ("plugin", p["id"]):
            continue
        i = p["id"]
        if p["state"] == "missing":
            if installable(i):
                acts.append({"kind": "plugin", "item": i, "old": "absent", "new": "installed+on",
                             "cmd": ["claude", "plugin", "install", i, "--scope", "local"]})
            else:
                acts.append({"kind": "report", "item": i, "old": "absent", "new": "missing (skipped)", "cmd": None})
        elif p["state"] == "needs-on":
            acts.append({"kind": "plugin", "item": i, "old": "off", "new": "on",
                         "cmd": ["claude", "plugin", "enable", i, "--scope", "local"]})
        elif p["state"] == "needs-off":
            acts.append({"kind": "plugin", "item": i, "old": "on", "new": "off",
                         "cmd": ["claude", "plugin", "disable", i, "--scope", "local"]})
    for c in row["connectors"]:
        if only and only != ("connector", c["name"]):
            continue
        if c["desired_off"] != c["actual_off"]:
            acts.append({"kind": "connector", "item": c["name"],
                         "old": "off" if c["actual_off"] else "on",
                         "new": "off" if c["desired_off"] else "on", "cmd": None})
    cw = row.get("context")
    if cw and cw.get("change") and (not only or only[0] == "context"):
        acts.append({"kind": "context", "item": WINDOW_KEY, "old": cw["actual"], "new": cw["desired"],
                     "outside": not cw["ours"] and cw["actual"] is not None, "cmd": None})
    return acts


def backup_claude_json(cfg):
    src = claude_json_path()
    if not os.path.exists(src):
        return None
    bdir = os.path.join(cfg.data_dir, "backups")
    os.makedirs(bdir, exist_ok=True)
    dst = os.path.join(bdir, "claude.json." + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    with open(src, "rb") as f, open(dst, "wb") as g:
        g.write(f.read())
    os.chmod(dst, 0o600)
    old = sorted(glob.glob(os.path.join(bdir, "claude.json.*")))
    for o in old[:-20]:
        try:
            os.unlink(o)
        except OSError:
            pass
    return dst


def detect_indent(text):
    m = re.match(r"\{\r?\n( +|\t)\S", text)
    if not m:
        return None if "\n" not in text.strip() else 2
    return "\t" if m.group(1) == "\t" else len(m.group(1))


def write_disabled_servers(abspath, desired_off_names, cfg=None):
    """Set projects[abs].disabledMcpServers to the desired claude.ai list,
    preserving non-claude.ai entries and every other key. Atomic + verified."""
    path = claude_json_path()
    with open(path, encoding="utf-8") as f:
        text = f.read()
    data = json.loads(text)
    projs = data.setdefault("projects", {})
    key = project_entry_key(data, abspath)
    entry = projs.setdefault(key, {})
    cur = entry.get("disabledMcpServers", []) or []
    want = [PREFIX + norm_conn(n) for n in desired_off_names]
    keep = [x for x in cur if (not x.startswith(PREFIX)) or x in want]
    new = keep + [w for w in want if w not in keep]
    if new == cur and "disabledMcpServers" in entry:
        return False
    entry["disabledMcpServers"] = new
    out = json.dumps(data, indent=detect_indent(text), ensure_ascii=False)
    if text.endswith("\n"):
        out += "\n"
    atomic_write(path, out)
    check = read_json(path, {})
    got = (check.get("projects", {}).get(key, {}) or {}).get("disabledMcpServers")
    if got != new:
        raise RuntimeError("verification of %s failed after write" % path)
    return True

# --------------------------------------------------------- context window
# Claude Code's auto-compact window lives in the project's settings.local.json as
# the top-level `autoCompactWindow`. Claude Code reads settings files from user to
# local. A token count there beats the per-model values (`modelSettings.<model>.
# autoCompactWindow`) that /autocompact saves in the user settings. "auto" does
# not: Claude Code then still uses such a per-model value (checked against Claude
# Code 2.1.337), so read_context_window reports them for the engine to warn about.
# The CLAUDE_CODE_AUTO_COMPACT_WINDOW environment variable beats everything
# (reported by the engine, never written).
WINDOW_KEY = "autoCompactWindow"
WINDOW_ENV = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"


def local_settings_path(abspath):
    return os.path.join(abspath, ".claude", "settings.local.json")


def _owned_path(cfg):
    return os.path.join(cfg.data_dir, "context-owned.json")


def load_window_owned(cfg):
    """{abs project path: the value ntk last wrote}. A value found in a file that
    differs from this was set outside ntk."""
    d = read_json(_owned_path(cfg), {})
    return d if isinstance(d, dict) else {}


def _save_window_owned(cfg, d):
    atomic_write(_owned_path(cfg), json.dumps(d, indent=2, sort_keys=True) + "\n")


def file_window(abspath):
    """The autoCompactWindow in the project's settings.local.json, or None."""
    d = read_json(local_settings_path(abspath), {})
    return d.get(WINDOW_KEY) if isinstance(d, dict) else None


def backup_local_settings(cfg, abspath):
    src = local_settings_path(abspath)
    if not os.path.exists(src):
        return None
    bdir = os.path.join(cfg.data_dir, "backups")
    os.makedirs(bdir, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.relpath(abspath, cfg.root) if abspath.startswith(cfg.root) else abspath)
    dst = os.path.join(bdir, "settings.local.%s.%s" % (slug.strip("_") or "root", datetime.datetime.now().strftime("%Y%m%d-%H%M%S")))
    with open(src, "rb") as f, open(dst, "wb") as g:
        g.write(f.read())
    os.chmod(dst, 0o600)
    old = sorted(glob.glob(os.path.join(bdir, "settings.local.*")), key=os.path.getmtime)
    for o in old[:-50]:
        try:
            os.unlink(o)
        except OSError:
            pass
    return dst


def write_context_window(cfg, abspath, value):
    """Set (value "auto" or int) or remove (value None) autoCompactWindow in the
    project's settings.local.json, keeping every other key and the file's indent.
    Backed up first, atomic, verified; records what ntk wrote. -> True if changed."""
    path = local_settings_path(abspath)
    text = ""
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            text = f.read()
    data = json.loads(text) if text.strip() else {}
    if not isinstance(data, dict):
        raise RuntimeError("%s is not a JSON object" % path)
    if data.get(WINDOW_KEY) == value and (value is not None or WINDOW_KEY not in data):
        return False
    backup_local_settings(cfg, abspath)
    if value is None:
        data.pop(WINDOW_KEY, None)
    else:
        data[WINDOW_KEY] = value
    indent = detect_indent(text) if text.strip() else 2
    body = json.dumps(data, indent=indent, ensure_ascii=False)
    if not text or text.endswith("\n"):
        body += "\n"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    atomic_write(path, body)
    if file_window(abspath) != value:
        raise RuntimeError("verification of %s failed after write" % path)
    owned = load_window_owned(cfg)
    key = os.path.realpath(abspath)
    if value is None:
        owned.pop(key, None)
    else:
        owned[key] = value
    _save_window_owned(cfg, owned)
    return True


def per_model_windows(abspath):
    """{model: window} from modelSettings.*.autoCompactWindow in the user
    settings and the project's settings.json (later wins). These are what an
    "auto" project value falls back to."""
    out = {}
    for p in (user_settings_path(), os.path.join(abspath, ".claude", "settings.json")):
        d = read_json(p, {}) or {}
        ms = d.get("modelSettings") if isinstance(d, dict) else None
        for m, v in (ms.items() if isinstance(ms, dict) else ()):
            if isinstance(v, dict) and v.get(WINDOW_KEY) is not None:
                out[m] = v[WINDOW_KEY]
    return out


def read_context_window(cfg, abspath):
    v = file_window(abspath)
    mine = load_window_owned(cfg).get(os.path.realpath(abspath))
    return {"value": v, "ours": v is not None and v == mine, "env": os.environ.get(WINDOW_ENV) or None,
            "per_model": per_model_windows(abspath)}


def _enable_after_install(ap, pid, out):
    try:
        run(["claude", "plugin", "enable", pid, "--scope", "local"], ap, 60)
    except Exception:
        pass


def execute_acts(cfg, rel, row, acts, only, ctx, out):
    """Run planned actions for one project. Plugins go through the `claude` CLI;
    connectors are written to ~/.claude.json (backed up once per run). -> rc."""
    ap = abs_of(cfg, rel)
    rc = 0
    conn_changes = [a for a in acts if a["kind"] == "connector"]
    for a in acts:
        if a["kind"] != "plugin":
            continue
        r = run(a["cmd"], ap, 120)
        if r.returncode != 0:
            out("FAILED %s: %s" % (" ".join(a["cmd"]), (r.stderr or r.stdout).strip()[:200]))
            rc = 1
            continue
        log_change(cfg, rel, "plugin:" + a["item"], a["old"], a["new"])
        out("%s: plugin %s %s -> %s" % (rel, a["item"], a["old"], a["new"]))
        if a["old"] == "absent":
            _enable_after_install(ap, a["item"], out)
    if conn_changes:
        if not ctx.get("backed_up"):
            backup_claude_json(cfg)
            ctx["backed_up"] = True
        desired_off = [c["name"] for c in row["connectors"] if c["desired_off"]]
        if only:  # only this connector: start from the actual list
            actual = actual_connectors_off(load_claude_json(), ap)
            name = only[1]
            desired_off = [x for x in actual if x != name] + ([name] if name in row["desired"]["connectors_off"] else [])
        write_disabled_servers(ap, desired_off)
        for a in conn_changes:
            log_change(cfg, rel, "connector:" + a["item"], a["old"], a["new"])
            out("%s: connector %s %s -> %s" % (rel, a["item"], a["old"], a["new"]))
    # after the plugin commands: the CLI writes the same settings.local.json, and
    # write_context_window re-reads it
    for a in acts:
        if a["kind"] != "context":
            continue
        try:
            write_context_window(cfg, ap, a["new"])
        except Exception as e:
            out("FAILED context window for %s: %s" % (rel, e))
            rc = 1
            continue
        old, new = _wfmt(a["old"]), _wfmt(a["new"])
        log_change(cfg, rel, "context:" + WINDOW_KEY, old, new)
        out("%s: context window %s -> %s%s" % (rel, old, new, " (was set outside ntk)" if a.get("outside") else ""))
    return rc


def _wfmt(v):
    return "unset" if v is None else fmt_window(v)


def stale_entries(cj, root):
    """~/.claude.json project entries under root whose folder no longer exists."""
    return [k for k in (cj.get("projects") or {})
            if (k == root or k.startswith(root + os.sep)) and not os.path.isdir(k)]


def prune_stale(cfg, cj, root, dry, out):
    """Drop ~/.claude.json project entries under root whose folder is gone.
    Backed up first, written atomically, verified. -> rc."""
    stale = stale_entries(cj, root)
    if not stale:
        return 0
    for k in stale:
        out("%s ~/.claude.json entry %s" % ("would remove" if dry else "removing", k))
    if dry:
        return 0
    path = claude_json_path()
    dst = backup_claude_json(cfg)
    with open(path, encoding="utf-8") as f:
        text = f.read()
    data = json.loads(text)
    projs = data.get("projects") or {}
    for k in stale:
        projs.pop(k, None)
    body = json.dumps(data, indent=detect_indent(text), ensure_ascii=False)
    if text.endswith("\n"):
        body += "\n"
    atomic_write(path, body)
    left = [k for k in stale if k in (read_json(path, {}).get("projects") or {})]
    if left:
        out("verification of %s failed: still has %s" % (path, ", ".join(left)))
        return 1
    for k in stale:
        log_change(cfg, k, "claude.json entry", "stale", "removed")
    if dst:
        out("backup of the old ~/.claude.json: %s" % dst)
    return 0


def collect_seen(lists, oi, connectors):
    """Every capability this machine knows about: plugins in any project's list,
    synced plugins in any org manifest, and the claude.ai connectors."""
    seen = {}

    def add(i, kind, org=None):
        e = seen.setdefault(i, {"kind": kind, "orgs": set()})
        if org:
            e["orgs"].add(org)
    cur = oi.get("id8")
    for pl in lists:
        for p in pl or []:
            if not _is_self(p["id"]):
                add(p["id"], "plugin", cur if p["id"].endswith("@synced") and cur else None)
    for o in oi.get("orgs", []):
        for n in o["plugins"]:
            add(n + "@synced", "plugin", o["id8"])
    for c in connectors or []:
        add(c, "connector", cur or None)
    return seen


def describe(cid, oi):
    """One-line description for synced plugins (from the org manifest), else ''."""
    if cid.endswith("@synced"):
        return (oi or {}).get("descriptions", {}).get(cid.split("@")[0], "")
    return ""


class ClaudeCodeAdapter(Adapter):
    """Adapter for Claude Code (plugins per project via `claude plugin ... --scope
    local`; claude.ai connectors via disabledMcpServers in ~/.claude.json). Thin
    wrappers over the module functions above so tests can patch `run` and friends."""
    name = "claude"
    label = "Claude Code"
    kinds = ("plugin", "mcp", "skill")
    scopes = ("project", "global", "account")
    can_install = True
    labels = {"plugin": "plugin", "plugins": "plugins",
              "connector": "claude.ai connector", "connectors": "claude.ai connectors",
              "account": "claude.ai org", "accounts": "claude.ai orgs",
              "account_short": "org", "accounts_short": "orgs",
              "product": "Claude Code", "brand": "Claude", "cli": "claude", "state_file": "~/.claude.json"}

    def unreadable_hint(self):
        return "(is `claude` on PATH and logged in?)"

    def owns(self, cid):
        return foreign_tool(cid) is None

    def is_self(self, pid):
        return _is_self(pid)

    def load_state(self):
        return load_claude_json()

    def connectors_off(self, state, path):
        return actual_connectors_off(state, path)

    def read_project(self, path):
        cj = load_claude_json()
        return {"connectors_off": actual_connectors_off(cj, path), "plugins_enabled": file_enabled_plugins(path),
                "context_window": file_window(path)}

    supports_context_window = True

    def read_context_window(self, cfg, path):
        return read_context_window(cfg, path)

    def list_available(self, root):
        return fetch_connectors(root)

    def list_plugins(self, path):
        return fetch_plugin_list(path)

    def account_info(self):
        return orgs_info()

    def stale_entries(self, state, root):
        return stale_entries(state, root)

    def prune_stale(self, cfg, state, root, dry, force, out):
        return prune_stale(cfg, state, root, dry, out)

    def discover_capabilities(self, lists, account, connectors):
        return collect_seen(lists, account, connectors)

    def describe(self, cid, account):
        return describe(cid, account)

    def is_account_scoped(self, pid):
        return pid.endswith("@synced")

    def is_global(self, pid):
        return is_global(pid)

    def set_global(self, pid, on, out):
        return set_global(pid, on, out)

    def account_wide(self):
        return account_wide()

    def installable(self, pid):
        return installable(pid)

    def missing_hint(self, pid, account):
        return missing_hint(pid, account)

    def plan(self, row, only=None):
        return plan_for(row, only)

    def apply(self, cfg, rel, row, acts, only, ctx, out):
        return execute_acts(cfg, rel, row, acts, only, ctx, out)
