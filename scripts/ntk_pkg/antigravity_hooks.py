"""Antigravity lifecycle hooks: SessionStart (protojson injectSteps) and
PreToolUse (per-project MCP/CLI gating, huddle anti-tamper, claim warnings).

File-only and fast: never shells out to `claude` or `agy`. Standard library only."""
import json
import os
import re
import shlex

from . import adapters, lifecycle, model
from .adapters import antigravity as ag
from .config import config_path, load_config, state_read, state_write

HUMAN_HUDDLE_CMDS = (
    "read", "room", "tier", "platform", "approve", "unapprove",
    "release", "tombstone", "decide", "declassify", "accept",
)
_HUMAN_HUDDLE_RE = re.compile(
    r"(?:^|[\s;|&(/])(?:ntk(?:\.py)?)\s+huddle\s+(?:" + "|".join(HUMAN_HUDDLE_CMDS) + r")\b"
)
_HUDDLE_PY_WRITE_RE = re.compile(
    r"\bntk_pkg\.huddle\b.*\b(?:human_|save_config|set_platform|approve|set_tier)\b", re.S
)
_SHELL_MUTATE_RE = re.compile(
    r"(?:>>?|\b(?:rm|mv|cp|tee|chmod|truncate|unlink|python3?|perl|ruby)\b|\bsed\s+-i\b)"
)
_VAR_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WRAPPERS = {"env", "command", "exec", "nohup", "nice", "time"}
_CTRL_TOKENS = {";", "&&", "||", "|", "&", "\n", "(", ")"}


def _parse_json(text):
    try:
        d = json.loads(text or "{}")
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _target_folders(data):
    raw = data.get("workspacePaths")
    items = [p for p in raw if isinstance(p, str) and p.strip()] if isinstance(raw, list) else []
    if not items:
        cwd = data.get("cwd")
        items = [cwd] if isinstance(cwd, str) and cwd.strip() else [os.getcwd()]
    out, seen = [], set()
    for p in items:
        rp = os.path.realpath(os.path.expanduser(p))
        if rp not in seen:
            seen.add(rp)
            out.append(rp)
    return out


def _eff_projects(cfg):
    return model.effective_projects(cfg, model.load_projects(cfg)["projects"])


def _has_unwired_skills(ap):
    sdir = os.path.join(ap, "skills")
    if not os.path.isdir(sdir):
        return False
    try:
        names = [n for n in os.listdir(sdir) if os.path.isfile(os.path.join(sdir, n, "SKILL.md"))]
    except OSError:
        return False
    if not names:
        return False
    if os.path.isfile(os.path.join(ap, ".agents", "skills.json")):
        return False
    ag_skills = os.path.join(ap, ".agents", "skills")
    return any(not os.path.isfile(os.path.join(ag_skills, n, "SKILL.md")) for n in names)


def _huddle_line(cfg, ap):
    try:
        from .huddle import service
        return service.hook_line(cfg, ap, platform=ag.NAME)
    except Exception:
        return ""


def session_start(stdin_text):
    """Build Antigravity SessionStart protojson output from stdin payload."""
    data = _parse_json(stdin_text)
    cfg = load_config()
    if cfg is None:
        hint = ("ntk: no config found. Create %s with "
                '{"root": "~/code", "data_dir": "~/code/_ntk"} to get started.' % config_path())
        if not os.path.exists(state_read(".hinted")):
            hinted = state_write(".hinted")
            os.makedirs(os.path.dirname(hinted), exist_ok=True)
            with open(hinted, "w", encoding="utf-8") as hf:
                hf.write("shown\n")
            return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": hint}}]})
        return "{}"

    folders = _target_folders(data)
    projects = _eff_projects(cfg)
    profiles, meta = model.load_profiles(cfg)
    adapter = ag.AntigravityAdapter()
    ag_avail = adapter.available()
    ag_state = adapter.load_state() if ag_avail else None
    avail_servers = adapter.list_available(cfg.root) if ag_avail else []

    msgs = []
    any_under_root = False
    seen_keys = set()

    for folder in folders:
        rel, key = model.find_project_key(cfg, projects, folder)
        if rel is None:
            continue
        any_under_root = True
        if key is None and rel != "." and not model._visible(rel.split(os.sep)[0]):
            continue
        if key is None:
            if rel not in seen_keys:
                seen_keys.add(rel)
                msgs.append("ntk: %s has no profile in Agent NTK. Offer /project-setup." % rel)
            continue
        if key in seen_keys:
            continue
        seen_keys.add(key)

        entry = projects[key]
        ap = model.abs_of(cfg, key)
        des = model.resolve(profiles, meta["default_profiles"], entry, avail_servers,
                            managed=adapters.managed)

        if ag_avail:
            off = ag.actual_off(ag_state, ap)
            if off is not None:
                act_off = set(off)
                c_off = sorted(c for c in set(des["connectors_off"]) - act_off if adapter.owns(c))
                c_on = sorted(c for c in act_off & set(des["connectors_on"]) if adapter.owns(c))
                bits = []
                if des["unknown"]:
                    bits.append("unknown profile(s) %s" % ", ".join(des["unknown"]))
                if c_off:
                    bits.append("%d MCP server(s) to deny" % len(c_off))
                if c_on:
                    bits.append("%d MCP server(s) to allow" % len(c_on))
                if bits:
                    label = "profiles %s" % (", ".join(des["own"]) or "none")
                    msgs.append("ntk: %s (%s) has Antigravity MCP drift (%s). Run `ntk apply`."
                                % (key, label, ", ".join(bits)))

        hl = _huddle_line(cfg, ap)
        if hl:
            msgs.append(hl)

        if (os.path.isfile(os.path.join(ap, "CLAUDE.md"))
                and not os.path.isfile(os.path.join(ap, "AGENTS.md"))
                and not os.path.isfile(os.path.join(ap, "GEMINI.md"))):
            msgs.append("ntk: %s has CLAUDE.md (no AGENTS.md) — read CLAUDE.md for project rules before editing." % key)

        if _has_unwired_skills(ap):
            msgs.append("ntk: %s has top-level skills/ not wired into .agents/skills.json." % key)

    if any_under_root:
        cap_hint = lifecycle._caps_hint(cfg, hook=True).strip()
        if cap_hint:
            msgs.append(cap_hint)

    if not msgs:
        return "{}"
    return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": "\n".join(msgs)}}]})


# --------------------------------------------------------- PreToolUse helpers
def _extract_subshells(text):
    """Extract inner command strings from $(...) and backticks."""
    out = []
    i, n = 0, len(text)
    in_single = False
    while i < n:
        ch = text[i]
        if ch == "\\" and not in_single:
            i += 2
            continue
        if ch == "'":
            in_single = not in_single
            i += 1
            continue
        if not in_single and ch == "$" and i + 1 < n and text[i + 1] == "(":
            depth, start, j = 1, i + 2, i + 2
            while j < n and depth > 0:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            if depth == 0:
                out.append(text[start:j - 1])
                i = j
                continue
        if not in_single and ch == "`":
            j = i + 1
            while j < n and text[j] != "`":
                if text[j] == "\\":
                    j += 2
                    continue
                j += 1
            if j < n:
                out.append(text[i + 1:j])
                i = j + 1
                continue
        i += 1
    return out


def _command_from_segment(tokens):
    """First executed command basename in one simple command token list, or None."""
    i, n = 0, len(tokens)
    while i < n:
        t = tokens[i]
        if _VAR_ASSIGN_RE.match(t):
            i += 1
            continue
        base = os.path.basename(t)
        if base in _WRAPPERS:
            i += 1
            while i < n and (tokens[i].startswith("-") or (base == "env" and _VAR_ASSIGN_RE.match(tokens[i]))):
                flag = tokens[i]
                i += 1
                if base == "env" and flag in ("-u", "-C", "-S") and i < n:
                    i += 1
                elif base == "nice" and flag == "-n" and i < n:
                    i += 1
            continue
        return base
    return None


def _executed_commands(cmdline):
    """List of command basenames actually executed by a shell command string."""
    if not isinstance(cmdline, str) or not cmdline.strip():
        return []
    found = []
    try:
        lex = shlex.shlex(cmdline, posix=True, punctuation_chars=";|&()\n")
        lex.whitespace = " \t\r"
        lex.whitespace_split = True
        tokens = list(lex)
    except ValueError:
        tokens = cmdline.split()

    seg = []
    for tok in tokens:
        if tok in _CTRL_TOKENS or tok == "\n":
            cmd = _command_from_segment(seg)
            if cmd:
                found.append(cmd)
            seg = []
        else:
            seg.append(tok)
    cmd = _command_from_segment(seg)
    if cmd:
        found.append(cmd)

    for sub in _extract_subshells(cmdline):
        found.extend(_executed_commands(sub))
    return found


def _is_huddle_path(cfg, file_path):
    if not file_path:
        return False
    rp = os.path.realpath(os.path.expanduser(file_path))
    hjson = os.path.realpath(os.path.join(cfg.data_dir, "huddle.json"))
    hdir = os.path.realpath(os.path.join(cfg.data_dir, "huddle"))
    return rp == hjson or rp == hdir or rp.startswith(hdir + os.sep)


def _huddle_cmd_denied(cfg, cmd):
    if not cmd:
        return None
    if _HUMAN_HUDDLE_RE.search(cmd):
        return "Blocked by Agent NTK: human-only `ntk huddle` subcommand."
    if _HUDDLE_PY_WRITE_RE.search(cmd):
        return "Blocked by Agent NTK: direct mutation of `ntk_pkg.huddle` is human-only."
    hdir = os.path.join(cfg.data_dir, "huddle")
    hjson = os.path.join(cfg.data_dir, "huddle.json")
    hdir_real = os.path.realpath(hdir)
    if any(p in cmd for p in (hdir, hjson, hdir_real, "huddle.json")):
        if _SHELL_MUTATE_RE.search(cmd):
            return "Blocked by Agent NTK: huddle config and audit logs are human-only; use the ntk-huddle MCP tools."
    return None


def _managed_keys(cfg, projects, folders):
    keys = []
    for folder in folders:
        _, key = model.find_project_key(cfg, projects, folder)
        if key is not None and key not in keys:
            keys.append(key)
    return keys


def _deny(reason):
    return json.dumps({"decision": "deny", "reason": reason})


def pretool(stdin_text):
    """Evaluate Antigravity PreToolUse payload and return protojson decision."""
    data = _parse_json(stdin_text)
    cfg = load_config()
    if cfg is None:
        return "{}"

    tc = data.get("toolCall")
    if not isinstance(tc, dict):
        return "{}"
    name = tc.get("name") or ""
    args = tc.get("args") if isinstance(tc.get("args"), dict) else {}
    folders = _target_folders(data)
    conv_id = data.get("conversationId")

    # Guard 1 & 2: edit_file / write_file (huddle anti-tamper + claim conflicts)
    if name in ("edit_file", "write_file"):
        fp = args.get("Path") or args.get("path") or ""
        if fp and not os.path.isabs(fp):
            fp = os.path.join(folders[0], fp)
        if _is_huddle_path(cfg, fp):
            return _deny("Blocked by Agent NTK: huddle config and audit logs are human-only; use the ntk-huddle MCP tools.")
        if fp:
            try:
                from .huddle import policy as hpolicy, service as hservice
                if os.path.exists(hpolicy.config_path(cfg.data_dir)):
                    hits = hservice.claim_conflicts(cfg, folders[0], conv_id, fp, platform=ag.NAME)
                    if hits:
                        return json.dumps({
                            "decision": "ask",
                            "reason": ("huddle: this file is inside a path another session has claimed (%s). "
                                       "Coordinate in the room or confirm to proceed." % "; ".join(hits[:3])),
                        })
            except Exception:
                pass
        return "{}"

    # Guard 3: call_mcp_tool (per-project MCP server gate)
    if name == "call_mcp_tool":
        server = args.get("ServerName") or args.get("serverName") or ""
        if not server or server.startswith(ag.SEAT_PREFIX):
            return "{}"
        if server not in ag.known_servers():
            return "{}"
        projects = _eff_projects(cfg)
        keys = _managed_keys(cfg, projects, folders)
        if not keys:
            return "{}"
        profiles, meta = model.load_profiles(cfg)
        cid = ag.mcp_id(server)
        for key in keys:
            des = model.resolve(profiles, meta["default_profiles"], projects[key], [cid],
                                managed=adapters.managed)
            if cid not in des["connectors_on"]:
                return _deny("Blocked by Agent NTK: project %s does not grant %s. "
                             "Attach a profile in ntk to allow it." % (key, cid))
        return "{}"

    # Guard 1 (shell) & Guard 4: run_command (huddle anti-tamper + Google CLI gate)
    if name == "run_command":
        cmd = args.get("CommandLine") or args.get("command") or ""
        reason = _huddle_cmd_denied(cfg, cmd)
        if reason:
            return _deny(reason)
        executed = _executed_commands(cmd)
        cli_hits = [c for c in executed if c in ag.GOOGLE_CLI_CONNECTORS]
        if not cli_hits:
            return "{}"
        projects = _eff_projects(cfg)
        keys = _managed_keys(cfg, projects, folders)
        if not keys:
            return "{}"
        profiles, meta = model.load_profiles(cfg)
        for cli_bin in cli_hits:
            conn_name = ag.GOOGLE_CLI_CONNECTORS[cli_bin]
            cli_id = "antigravity:cli:" + cli_bin
            for key in keys:
                des = model.resolve(
                    profiles, meta["default_profiles"], projects[key], [conn_name, cli_id],
                    managed=lambda c, cid=cli_id: adapters.managed(c) or c == cid,
                )
                denied = des["denied_by"]["connector"]
                allowed = (conn_name in des["connectors_on"] or cli_id in des["connectors_on"])
                if conn_name in denied or cli_id in denied or not allowed:
                    return _deny("Blocked by Agent NTK: project %s does not grant %s (CLI `%s`). "
                                 "Attach the matching profile in ntk." % (key, conn_name, cli_bin))
        return "{}"

    return "{}"
