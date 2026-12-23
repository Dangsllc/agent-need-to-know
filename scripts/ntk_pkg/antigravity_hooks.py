"""Antigravity lifecycle hooks: SessionStart (protojson injectSteps) and
PreToolUse (per-project MCP/CLI gating, protected-file write guards, claim warnings).

Real Antigravity PreToolUse payloads verified empirically:
- edit_file:     args = Path, Target, Replacement
- write_file:    args = Path, Content, Overwrite
- call_mcp_tool: args = ServerName, ToolName, Arguments
- run_command:   args = CommandLine, ...

This hook is a guardrail, not a security boundary: a same-user process can bypass
shell parsing or access local files directly. File-only and fast; standard library only."""
import json
import os
import re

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
_SCRIPT_WRITE_RE = re.compile(
    r"""(?:["'](?:w|a|w\+|r\+|a\+|wb|ab|x)["']|\b(?:write_text|write_bytes|atomic_write|"""
    r"""save_config|save_profiles|save_projects|write_json|write_versioned|rmtree|"""
    r"""O_WRONLY|O_RDWR|O_CREAT)\b|\.(?:unlink|remove|rename|replace|writeFile|writeFileSync)\()"""
)
_VAR_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_SHELL_KEYWORDS = {"if", "then", "elif", "else", "fi", "do", "done", "while", "until", "{", "}", "!", "coproc"}
_SIMPLE_WRAPPERS = {"env", "command", "exec", "nohup", "nice", "time"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "ash", "mksh"}
_MUTATE_CMDS = {"rm", "mv", "tee", "chmod", "chown", "truncate", "unlink", "touch", "ln", "dd", "install"}
_SCRIPT_CMDS = {"python", "python3", "node", "perl", "ruby"}
_OUT_REDIR_RE = re.compile(r"^(?:\d*&?>{1,2}|<>)$")
_SHORT_C_FLAG_RE = re.compile(r"^-[A-Za-z]*c[A-Za-z]*$")

_SUDO_ARG_FLAGS = {"-u", "-g", "-C", "-h", "-p", "-r", "-t", "-U", "-D", "-R", "-T"}
_TIMEOUT_ARG_FLAGS = {"-k", "-s", "--kill-after", "--signal"}
_XARGS_ARG_FLAGS = {"-I", "-J", "-L", "-n", "-P", "-s", "-d", "-E", "-a", "-R", "-S"}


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


# --------------------------------------------------------- shell lexer & analyzer
def _extract_subshells(text):
    """Extract inner command strings from $(...) and backticks outside single quotes."""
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


def _tokenize_shell(cmdline):
    """POSIX-style shell tokenizer returning ([(kind, text, dynamic)], uncertain_reasons).

    Splits adjacent operators cleanly (e.g. `)&&` -> `)` + `&&`), skips unquoted `#`
    comments to newline, handles blank lines, separates fd/redirection operators,
    and flags unterminated quotes/escapes as uncertain."""
    tokens = []
    uncertain = []
    i, n = 0, len(cmdline)
    buf = []
    in_word = False
    dyn = False

    def flush():
        nonlocal buf, in_word, dyn
        if in_word:
            tokens.append(("word", "".join(buf), dyn))
            buf = []
            in_word = False
            dyn = False

    while i < n:
        ch = cmdline[i]

        # Whitespace (spaces/tabs/CR)
        if ch in " \t\r":
            flush()
            i += 1
            continue

        # Newline (command separator)
        if ch == "\n":
            flush()
            tokens.append(("ctrl", "\n", False))
            i += 1
            continue

        # Unquoted comment at word start
        if ch == "#" and not in_word:
            while i < n and cmdline[i] != "\n":
                i += 1
            continue

        # Single-quoted string (no expansion)
        if ch == "'":
            in_word = True
            i += 1
            start = i
            while i < n and cmdline[i] != "'":
                i += 1
            if i >= n:
                uncertain.append("unterminated single quote")
                buf.append(cmdline[start:])
                break
            buf.append(cmdline[start:i])
            i += 1
            continue

        # Double-quoted string (tracks $var / $(...) / `...`)
        if ch == '"':
            in_word = True
            i += 1
            closed = False
            while i < n:
                c = cmdline[i]
                if c == '"':
                    closed = True
                    i += 1
                    break
                if c == "\\" and i + 1 < n:
                    if cmdline[i + 1] in ('"', "\\", "$", "`", "\n"):
                        buf.append(cmdline[i + 1])
                    else:
                        buf.append(c)
                        buf.append(cmdline[i + 1])
                    i += 2
                    continue
                if c == "$" and i + 1 < n and (cmdline[i + 1].isalpha() or cmdline[i + 1] in "_({@*#?0123456789"):
                    dyn = True
                elif c == "`":
                    dyn = True
                buf.append(c)
                i += 1
            if not closed:
                uncertain.append("unterminated double quote")
            continue

        # Backslash escape outside quotes
        if ch == "\\":
            if i + 1 >= n:
                uncertain.append("trailing backslash")
                break
            if cmdline[i + 1] == "\n":
                i += 2
                continue
            in_word = True
            buf.append(cmdline[i + 1])
            i += 2
            continue

        # Multi-char control / redir operators
        two = cmdline[i:i + 2]
        three = cmdline[i:i + 3]
        if three in ("<<<", "&>>"):
            flush()
            tokens.append(("redir", three, False))
            i += 3
            continue
        if two in ("&&", "||", ";;", "|&"):
            flush()
            tokens.append(("ctrl", two, False))
            i += 2
            continue
        if two in (">>", "<<", "<&", ">&", "<>", "&>"):
            if in_word and "".join(buf).isdigit() and not dyn:
                op = "".join(buf) + two
                buf, in_word, dyn = [], False, False
                tokens.append(("redir", op, False))
            else:
                flush()
                tokens.append(("redir", two, False))
            i += 2
            continue

        # Single-char control operators
        if ch in ";|&()":
            flush()
            tokens.append(("ctrl", ch, False))
            i += 1
            continue

        # Single-char redirections (> or <), merging leading fd digits like 2>
        if ch in "><":
            if in_word and "".join(buf).isdigit() and not dyn:
                op = "".join(buf) + ch
                buf, in_word, dyn = [], False, False
                tokens.append(("redir", op, False))
            else:
                flush()
                tokens.append(("redir", ch, False))
            i += 1
            continue

        # Unquoted $(...) stays inside the current word (marks dynamic)
        if ch == "$" and i + 1 < n and cmdline[i + 1] == "(":
            in_word = True
            dyn = True
            depth, start, j = 1, i, i + 2
            while j < n and depth > 0:
                if cmdline[j] == "\\":
                    j += 2
                    continue
                if cmdline[j] == "(":
                    depth += 1
                elif cmdline[j] == ")":
                    depth -= 1
                j += 1
            if depth != 0:
                uncertain.append("unterminated command substitution")
                buf.append(cmdline[start:])
                i = n
            else:
                buf.append(cmdline[start:j])
                i = j
            continue

        # Unquoted backtick stays inside the current word (marks dynamic)
        if ch == "`":
            in_word = True
            dyn = True
            j = i + 1
            while j < n and cmdline[j] != "`":
                if cmdline[j] == "\\":
                    j += 2
                    continue
                j += 1
            if j >= n:
                uncertain.append("unterminated backtick")
                buf.append(cmdline[i:])
                i = n
            else:
                buf.append(cmdline[i:j + 1])
                i = j + 1
            continue

        # Unquoted $var / ${var}
        if ch == "$" and i + 1 < n and (cmdline[i + 1].isalpha() or cmdline[i + 1] in "_{@*#?0123456789"):
            dyn = True

        in_word = True
        buf.append(ch)
        i += 1

    flush()
    return tokens, uncertain


def _analyze_words(words, commands, segments, out_redirects, uncertain, depth):
    """Unwrap shell keywords, env assignments, and command wrappers recursively."""
    if depth > 8:
        uncertain.append("nested command depth limit")
        return
    i, n = 0, len(words)
    while i < n:
        tok, dyn = words[i]
        if tok in _SHELL_KEYWORDS:
            i += 1
            continue
        if tok in ("for", "select", "case"):
            return
        if _VAR_ASSIGN_RE.match(tok):
            i += 1
            continue

        if dyn:
            uncertain.append("dynamic command in command position")
            return

        base = os.path.basename(tok)

        if base in _SIMPLE_WRAPPERS:
            i += 1
            while i < n:
                w, _ = words[i]
                if w == "--":
                    i += 1
                    break
                if w.startswith("-") or (base == "env" and _VAR_ASSIGN_RE.match(w)):
                    i += 1
                    if base == "env" and w in ("-u", "-C", "-S") and i < n:
                        i += 1
                    elif base == "nice" and w == "-n" and i < n:
                        i += 1
                    continue
                break
            continue

        if base == "sudo":
            i += 1
            while i < n:
                w, _ = words[i]
                if w == "--":
                    i += 1
                    break
                if w in _SUDO_ARG_FLAGS:
                    i += 2
                    continue
                if w.startswith("-") or _VAR_ASSIGN_RE.match(w):
                    i += 1
                    continue
                break
            continue

        if base == "timeout":
            i += 1
            while i < n:
                w, _ = words[i]
                if w == "--":
                    i += 1
                    break
                if w in _TIMEOUT_ARG_FLAGS:
                    i += 2
                    continue
                if w.startswith("-"):
                    i += 1
                    continue
                break
            if i < n:  # skip duration positional argument (e.g. 10, 30s)
                i += 1
            continue

        if base == "xargs":
            i += 1
            while i < n:
                w, _ = words[i]
                if w == "--":
                    i += 1
                    break
                if w in _XARGS_ARG_FLAGS:
                    i += 2
                    continue
                if w.startswith("-"):
                    i += 1
                    continue
                break
            continue

        if base == "eval":
            rest = words[i + 1:]
            if any(d for _, d in rest):
                uncertain.append("dynamic eval")
            if rest:
                sub_c, sub_s, sub_r, sub_u = _analyze_shell(" ".join(w for w, _ in rest), depth + 1)
                commands.extend(sub_c)
                segments.extend(sub_s)
                out_redirects.extend(sub_r)
                uncertain.extend(sub_u)
            return

        if base in _SHELLS:
            j = i + 1
            script = None
            while j < n:
                w, d = words[j]
                if w == "--":
                    break
                if _SHORT_C_FLAG_RE.match(w):
                    if j + 1 < n:
                        script = words[j + 1]
                    else:
                        uncertain.append("missing shell -c argument")
                    break
                if w == "-o" and j + 1 < n:
                    j += 2
                    continue
                if w.startswith("-"):
                    j += 1
                    continue
                break
            if script is not None:
                stext, sdyn = script
                if sdyn:
                    uncertain.append("dynamic shell -c")
                sub_c, sub_s, sub_r, sub_u = _analyze_shell(stext, depth + 1)
                commands.extend(sub_c)
                segments.extend(sub_s)
                out_redirects.extend(sub_r)
                uncertain.extend(sub_u)
                return
            commands.append(base)
            segments.append((base, [w for w, _ in words[i:]]))
            return

        if base == "find":
            commands.append(base)
            segments.append((base, [w for w, _ in words[i:]]))
            j = i + 1
            while j < n:
                w, _ = words[j]
                if w in ("-exec", "-execdir", "-ok", "-okdir"):
                    k = j + 1
                    inner = []
                    while k < n and words[k][0] not in (";", "+"):
                        inner.append(words[k])
                        k += 1
                    if inner:
                        _analyze_words(inner, commands, segments, out_redirects, uncertain, depth + 1)
                    j = k + 1
                    continue
                j += 1
            return

        commands.append(base)
        segments.append((base, [w for w, _ in words[i:]]))
        return


def _analyze_shell(cmdline, depth=0):
    """Analyze a shell command string.
    -> (commands, segments, out_redirects, uncertain_reasons)."""
    if not isinstance(cmdline, str) or not cmdline.strip():
        return [], [], [], []
    if depth > 8:
        return [], [], [], ["nested command depth limit"]

    tokens, uncertain = _tokenize_shell(cmdline)
    commands, segments, out_redirects = [], [], []

    def process_seg(seg):
        if not seg:
            return
        words = []
        idx, m = 0, len(seg)
        while idx < m:
            kind, text, dyn = seg[idx]
            if kind == "redir":
                target = seg[idx + 1][1] if idx + 1 < m and seg[idx + 1][0] == "word" else ""
                if _OUT_REDIR_RE.match(text) and target:
                    out_redirects.append((text, target))
                idx += 2 if target else 1
                continue
            words.append((text, dyn))
            idx += 1
        if words:
            _analyze_words(words, commands, segments, out_redirects, uncertain, depth)

    cur = []
    for tok in tokens:
        if tok[0] == "ctrl":
            process_seg(cur)
            cur = []
        else:
            cur.append(tok)
    process_seg(cur)

    for sub in _extract_subshells(cmdline):
        sub_c, sub_s, sub_r, sub_u = _analyze_shell(sub, depth + 1)
        commands.extend(sub_c)
        segments.extend(sub_s)
        out_redirects.extend(sub_r)
        uncertain.extend(sub_u)

    return commands, segments, out_redirects, uncertain


def _executed_commands(cmdline):
    """List of command basenames actually executed by a shell command string."""
    return _analyze_shell(cmdline)[0]


# --------------------------------------------------------- protected files
def _protected_targets(cfg):
    dd = os.path.realpath(cfg.data_dir)
    return (
        os.path.join(dd, "huddle.json"),
        os.path.join(dd, "profiles.json"),
        os.path.join(dd, "projects.json"),
        os.path.join(dd, "huddle"),
    )


def _is_protected_path(cfg, file_path):
    if not file_path:
        return False
    rp = os.path.realpath(os.path.expanduser(file_path))
    hjson, pprof, pproj, hdir = _protected_targets(cfg)
    return rp in (hjson, pprof, pproj, hdir) or rp.startswith(hdir + os.sep)


def _arg_mentions_protected(cfg, arg, cwd=None):
    if not isinstance(arg, str) or not arg:
        return False
    hjson, pprof, pproj, hdir = _protected_targets(cfg)
    raw_dd = os.path.abspath(os.path.expanduser(cfg.data_dir))
    # Direct path resolution check
    cand = os.path.expanduser(arg)
    if not os.path.isabs(cand) and cwd:
        cand = os.path.join(cwd, cand)
    if os.path.isabs(cand) and _is_protected_path(cfg, cand):
        return True
    # Substring check for inline scripts / path expressions
    for p in (
        hjson, pprof, pproj, hdir,
        os.path.join(raw_dd, "huddle.json"),
        os.path.join(raw_dd, "profiles.json"),
        os.path.join(raw_dd, "projects.json"),
        os.path.join(raw_dd, "huddle"),
    ):
        if p in arg:
            return True
    return False


def _protected_cmd_denied(cfg, cmd, segments, out_redirects, cwd=None):
    if not cmd:
        return None
    if _HUMAN_HUDDLE_RE.search(cmd):
        return "Blocked by Agent NTK: human-only `ntk huddle` subcommand."
    if _HUDDLE_PY_WRITE_RE.search(cmd):
        return "Blocked by Agent NTK: direct mutation of `ntk_pkg.huddle` is human-only."

    # 1. Output redirections targeting protected files (ignores 2>/dev/null, 1>&2, etc.)
    for _, target in out_redirects:
        if _arg_mentions_protected(cfg, target, cwd):
            return "Blocked by Agent NTK: NTK config and huddle files (profiles.json, projects.json, huddle.json, huddle/) cannot be modified directly."

    # 2. Mutating commands targeting protected files
    for base, argv in segments:
        args = argv[1:]
        if base in _MUTATE_CMDS:
            if any(_arg_mentions_protected(cfg, a, cwd) for a in args):
                return "Blocked by Agent NTK: NTK config and huddle files (profiles.json, projects.json, huddle.json, huddle/) cannot be modified directly."
        elif base == "cp":
            non_flags = [a for a in args if not a.startswith("-")]
            if non_flags and _arg_mentions_protected(cfg, non_flags[-1], cwd):
                return "Blocked by Agent NTK: NTK config and huddle files (profiles.json, projects.json, huddle.json, huddle/) cannot be modified directly."
        elif base in ("sed", "perl", "ruby"):
            in_place = any(a == "-i" or a.startswith("-i") for a in args)
            if in_place and any(_arg_mentions_protected(cfg, a, cwd) for a in args):
                return "Blocked by Agent NTK: NTK config and huddle files (profiles.json, projects.json, huddle.json, huddle/) cannot be modified directly."
        if base in _SCRIPT_CMDS:
            joined = " ".join(args)
            if _arg_mentions_protected(cfg, joined, cwd) and _SCRIPT_WRITE_RE.search(joined):
                return "Blocked by Agent NTK: NTK config and huddle files (profiles.json, projects.json, huddle.json, huddle/) cannot be modified directly."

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


def _ask(reason):
    return json.dumps({"decision": "ask", "reason": reason})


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

    # Guard 1 & 2: edit_file / write_file (protected-file guard + huddle claim conflicts)
    if name in ("edit_file", "write_file"):
        fp = args.get("Path") or args.get("path") or ""
        if fp and not os.path.isabs(fp):
            fp = os.path.join(folders[0], fp)
        if _is_protected_path(cfg, fp):
            return _deny("Blocked by Agent NTK: NTK config and huddle files (profiles.json, projects.json, "
                         "huddle.json, huddle/) cannot be edited directly; use `ntk` or the ntk-huddle MCP tools.")
        if fp:
            try:
                from .huddle import policy as hpolicy, service as hservice
                if os.path.exists(hpolicy.config_path(cfg.data_dir)):
                    hits = hservice.claim_conflicts(cfg, folders[0], conv_id, fp, platform=ag.NAME)
                    if hits:
                        return _ask("huddle: this file is inside a path another session has claimed (%s). "
                                    "Coordinate in the room or confirm to proceed." % "; ".join(hits[:3]))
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

    # Guard 1 (shell) & Guard 4: run_command (protected-file guard + Google CLI gate + ask on uncertain)
    if name == "run_command":
        cmd = args.get("CommandLine") or args.get("command") or ""
        executed, segments, out_redirects, uncertain = _analyze_shell(cmd)
        reason = _protected_cmd_denied(cfg, cmd, segments, out_redirects, cwd=folders[0])
        if reason:
            return _deny(reason)
        projects = _eff_projects(cfg)
        keys = _managed_keys(cfg, projects, folders)
        if not keys:
            return "{}"
        cli_hits = [c for c in executed if c in ag.GOOGLE_CLI_CONNECTORS]
        if cli_hits:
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
        if uncertain:
            return _ask("Agent NTK could not parse this command with confidence (%s); confirm to proceed."
                        % ", ".join(dict.fromkeys(uncertain)))
        return "{}"

    return "{}"
