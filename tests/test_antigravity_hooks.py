"""Antigravity native plugin packaging, SessionStart protojson hook, and
PreToolUse gating (MCP servers, Google CLI plugins, huddle guards)."""
import json
import os
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))
ENTRY = os.path.join(REPO, "scripts", "ntk.py")

from ntk_pkg import antigravity_hooks as agh, engine  # noqa: E402
from ntk_pkg.adapters import antigravity as ag  # noqa: E402
from ntk_pkg.huddle import policy as hpolicy, service as hservice  # noqa: E402
from test_antigravity import AgEnv, S2  # noqa: E402
from test_core import PROFILES, jdump, jload  # noqa: E402


class ManifestAndAdapter(AgEnv):
    def test_root_plugin_and_hooks_manifests(self):
        with open(os.path.join(REPO, "plugin.json"), encoding="utf-8") as f:
            pj = json.load(f)
        self.assertEqual(pj["name"], "agent-need-to-know")
        with open(os.path.join(REPO, "hooks.json"), encoding="utf-8") as f:
            hj = json.load(f)
        spec = hj["agent-need-to-know"]
        self.assertEqual(len(spec["SessionStart"]), 1)
        self.assertIn("--format antigravity", spec["SessionStart"][0]["command"])
        self.assertLessEqual(spec["SessionStart"][0]["timeout"], 10)
        pre = spec["PreToolUse"][0]
        self.assertIn("run_command", pre["matcher"])
        self.assertIn("call_mcp_tool", pre["matcher"])
        self.assertIn("edit_file", pre["matcher"])
        self.assertIn("antigravity-pretool", pre["hooks"][0]["command"])

    def test_is_self_excluded_from_global_and_discovery(self):
        self.fixture_home()
        a = ag.AntigravityAdapter()
        self.assertTrue(a.is_self("antigravity:plugin:agent-need-to-know"))
        self.assertFalse(a.is_global("antigravity:plugin:agent-need-to-know"))
        self.assertTrue(a.is_global("antigravity:plugin:gdocs"))
        disc = a.discover_capabilities(
            [[{"id": "antigravity:plugin:agent-need-to-know", "enabled": True},
              {"id": "antigravity:plugin:gdocs", "enabled": True}]],
            {}, [],
        )
        self.assertNotIn("antigravity:plugin:agent-need-to-know", disc)
        self.assertIn("antigravity:plugin:gdocs", disc)

        self.ag_plugins = [
            {"id": "antigravity:plugin:agent-need-to-know", "enabled": True, "scope": "user"},
            {"id": "antigravity:plugin:gdocs", "enabled": True, "scope": "user"},
        ]
        gs = engine.global_status(self.cfg())
        ids = [g["id"] for g in gs]
        self.assertNotIn("antigravity:plugin:agent-need-to-know", ids)
        self.assertIn("antigravity:plugin:gdocs", ids)

    def test_read_project_is_file_only(self):
        self.fixture_home()
        self.project("p1", [self.app], deny=["mcp(memory/*)"])
        a = ag.AntigravityAdapter()
        st = a.read_project(self.app)
        self.assertEqual(st["connectors_off"], [S2])
        self.assertEqual(self.ag_cmds, [])


class SessionStartHook(AgEnv):
    def test_protojson_drift_and_readiness_hints(self):
        self.fixture_home()
        self.project("p1", [self.app], deny=[])  # memory is NOT denied, profile doesn't grant it -> drift
        with open(os.path.join(self.app, "CLAUDE.md"), "w", encoding="utf-8") as f:
            f.write("# rules\n")
        os.makedirs(os.path.join(self.app, "skills", "demo"))
        with open(os.path.join(self.app, "skills", "demo", "SKILL.md"), "w", encoding="utf-8") as f:
            f.write("---\nname: demo\ndescription: x\n---\n")

        payload = json.dumps({"cwd": self.app, "workspacePaths": [self.app]})
        out = json.loads(agh.session_start(payload))
        msg = out["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertIn("Antigravity MCP drift", msg)
        self.assertIn("has CLAUDE.md (no AGENTS.md)", msg)
        self.assertIn("top-level skills/ not wired into .agents/skills.json", msg)

        # Adding AGENTS.md and .agents/skills.json clears those hints
        with open(os.path.join(self.app, "AGENTS.md"), "w", encoding="utf-8") as f:
            f.write("# shared\n")
        os.makedirs(os.path.join(self.app, ".agents"))
        jdump({"entries": [{"path": "skills"}]}, os.path.join(self.app, ".agents", "skills.json"))
        out2 = json.loads(agh.session_start(payload))
        msg2 = out2["injectSteps"][0]["systemMessage"]["systemMessage"]
        self.assertNotIn("CLAUDE.md", msg2)
        self.assertNotIn("skills/", msg2)

    def test_outside_root_and_invalid_json_are_silent(self):
        outside = os.path.join(self.t, "outside")
        os.makedirs(outside)
        self.assertEqual(json.loads(agh.session_start(json.dumps({"cwd": outside}))), {})
        self.assertEqual(json.loads(agh.session_start("{not json")), {})

    def test_cli_subprocess_fast_and_valid_json(self):
        self.fixture_home()
        self.project("p1", [self.app], deny=[])
        t0 = time.time()
        r = subprocess.run(
            [sys.executable, ENTRY, "check", "--hook", "--format", "antigravity"],
            input=json.dumps({"cwd": self.app, "workspacePaths": [self.app]}),
            env=dict(os.environ), capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(time.time() - t0, 1.0)
        out = json.loads(r.stdout)
        self.assertIn("injectSteps", out)


class PreToolHook(AgEnv):
    def _call(self, name, args, folders=None, conv="c1"):
        folders = folders if folders is not None else [self.app]
        payload = json.dumps({
            "conversationId": conv,
            "cwd": folders[0],
            "workspacePaths": folders,
            "toolCall": {"id": "t1", "name": name, "args": args},
        })
        return json.loads(agh.pretool(payload))

    def test_mcp_gate_allow_deny_and_multifolder(self):
        self.fixture_home()
        self.profile([S2], to=("app",))
        # Granted in app -> allow
        self.assertEqual(self._call("call_mcp_tool", {"ServerName": "memory"}, [self.app]), {})
        # Not granted in other -> deny
        res = self._call("call_mcp_tool", {"ServerName": "memory"}, [self.other])
        self.assertEqual(res["decision"], "deny")
        self.assertIn("antigravity:mcp:memory", res["reason"])
        # Multi-folder workspace with app + other -> deny wins
        res2 = self._call("call_mcp_tool", {"ServerName": "memory"}, [self.app, self.other])
        self.assertEqual(res2["decision"], "deny")
        # Huddle seat server is not blocked by MCP profile gate
        self.assertEqual(self._call("call_mcp_tool", {"ServerName": "ntk-huddle-app-123456"}, [self.other]), {})

    def test_google_cli_gating_and_command_parsing(self):
        self.fixture_home()
        prof = dict(PROFILES, profiles=dict(PROFILES["profiles"],
                                            mail={"plugins": [], "connectors": ["Gmail", "Google Drive"]}))
        jdump(prof, os.path.join(self.data, "profiles.json"))
        pr = jload(os.path.join(self.data, "projects.json"))
        pr["projects"]["app"]["profiles"].append("mail")
        jdump(pr, os.path.join(self.data, "projects.json"))

        # Allowed in app
        self.assertEqual(self._call("run_command", {"CommandLine": "AGY_ACCOUNT=a@example.com gmail search hi"}, [self.app]), {})
        self.assertEqual(self._call("run_command", {"CommandLine": "ls && /tmp/exeboxtools/gdrive list"}, [self.app]), {})
        # Denied in app for ungranted gdocs
        r_docs = self._call("run_command", {"CommandLine": "gdocs read 123"}, [self.app])
        self.assertEqual(r_docs["decision"], "deny")
        self.assertIn("Google Docs", r_docs["reason"])
        # Denied in other for gmail & subshell gdrive
        self.assertEqual(self._call("run_command", {"CommandLine": "gmail send --to a@example.com"}, [self.other])["decision"], "deny")
        self.assertEqual(self._call("run_command", {"CommandLine": "echo $(gdrive list)"}, [self.other])["decision"], "deny")
        # Non-invoking commands are NOT false-blocked
        for safe in ('echo "gmail && gdrive"', "which gmail", "grep gmail README.md", "cat gmail.txt"):
            self.assertEqual(self._call("run_command", {"CommandLine": safe}, [self.other]), {}, safe)

    def test_wrapped_and_compound_commands_denied(self):
        self.fixture_home()
        wrapped = [
            'bash -c "gmail search hi"',
            "sh -c 'gdrive list'",
            'zsh -lc "gmail send"',
            "sudo gmail list",
            "sudo -u root gmail list",
            "timeout 10 gmail list",
            "timeout -k 5 30s gdrive list",
            "echo a | xargs gmail",
            "echo a | xargs -I {} -n 1 gmail send {}",
            'eval "gmail list"',
            r"find . -name '*.txt' -exec gmail {} \;",
            "find . -execdir gdrive {} +",
            "if true; then gmail list; fi",
            "for x in a b; do gdrive list; done",
            "{ gmail list; }",
            "! gmail list",
            "</dev/null gmail list",
            "2>/dev/null gmail list",
            ">out.txt gmail list",
            "\n\ngmail list",
            "# comment\ngmail list",
            "(true)&&gmail list",
        ]
        for cmd in wrapped:
            res = self._call("run_command", {"CommandLine": cmd}, [self.other])
            self.assertEqual(res.get("decision"), "deny", "expected deny for: %r (got %r)" % (cmd, res))

    def test_uncertain_commands_return_ask_and_safe_var_args_allow(self):
        self.fixture_home()
        uncertain = [
            "$CMD list",
            "${BIN} list",
            "c=gmail; $c list",
            'bash -c "$cmd"',
            'eval "$cmd"',
            "echo a | xargs $cmd",
            "$(echo gmail) list",
            'echo "unterminated',
        ]
        for cmd in uncertain:
            res = self._call("run_command", {"CommandLine": cmd}, [self.other])
            self.assertEqual(res.get("decision"), "ask", "expected ask for: %r (got %r)" % (cmd, res))

        # Normal scripts with $var only in argument position are parsed with confidence and allowed
        for safe in (
            "for f in a b; do echo $f; done",
            'if true; then cat "$FILE"; fi',
            "cat $FILE | head -n 5",
        ):
            self.assertEqual(self._call("run_command", {"CommandLine": safe}, [self.other]), {}, safe)

    def test_profiles_and_projects_protected_and_readonly_allowed(self):
        self.fixture_home()
        p_prof = os.path.join(self.data, "profiles.json")
        p_proj = os.path.join(self.data, "projects.json")
        p_hud = os.path.join(self.data, "huddle.json")
        p_hdir = os.path.join(self.data, "huddle")

        # Real Antigravity edit_file (Path/Target/Replacement) and write_file (Path/Content/Overwrite)
        for p in (p_prof, p_proj, p_hud, os.path.join(p_hdir, "r.jsonl")):
            self.assertEqual(
                self._call("edit_file", {"Path": p, "Target": "a", "Replacement": "b"}, [self.app]).get("decision"),
                "deny", p,
            )
            self.assertEqual(
                self._call("write_file", {"Path": p, "Content": "{}", "Overwrite": True}, [self.app]).get("decision"),
                "deny", p,
            )

        # Mutating shell commands targeting profiles.json / projects.json / huddle.json -> deny
        mutating = [
            "echo {} > " + p_prof,
            "echo {} >> " + p_proj,
            "rm " + p_proj,
            "mv " + p_prof + " /tmp/x",
            "sed -i '' 's/a/b/' " + p_proj,
            'python3 -c \'open("%s", "w").write("{}")\'' % p_prof,
            "echo {} > " + p_hud,
        ]
        for cmd in mutating:
            res = self._call("run_command", {"CommandLine": cmd}, [self.app])
            self.assertEqual(res.get("decision"), "deny", "expected deny for: %r (got %r)" % (cmd, res))

        # Read-only commands mentioning huddle.json / profiles.json / projects.json -> allow
        readonly = [
            "cat " + p_hud,
            "cat " + p_hud + " 2>/dev/null",
            "jq . " + p_prof,
            "grep foo " + p_proj,
            "ls -la " + p_hdir,
            'python3 -c \'import json; print(json.load(open("%s")))\'' % p_hud,
            "ntk huddle list",
        ]
        for cmd in readonly:
            res = self._call("run_command", {"CommandLine": cmd}, [self.app])
            self.assertEqual(res, {}, "expected allow for read-only cmd: %r (got %r)" % (cmd, res))

    def test_huddle_anti_tamper_and_claim_conflict(self):
        self.fixture_home()
        # Edit huddle.json or huddle/* -> deny
        hjson = os.path.join(self.data, "huddle.json")
        self.assertEqual(self._call("edit_file", {"Path": hjson}, [self.app])["decision"], "deny")
        self.assertEqual(self._call("write_file", {"Path": os.path.join(self.data, "huddle", "r.jsonl")}, [self.app])["decision"], "deny")
        # Human-only CLI subcommands -> deny; read-only -> allow
        self.assertEqual(self._call("run_command", {"CommandLine": "ntk huddle approve app r1"}, [self.app])["decision"], "deny")
        self.assertEqual(self._call("run_command", {"CommandLine": "python3 scripts/ntk.py huddle release r1 1"}, [self.app])["decision"], "deny")
        self.assertEqual(self._call("run_command", {"CommandLine": "ntk huddle list"}, [self.app]), {})
        # Shell write to huddle.json -> deny
        self.assertEqual(self._call("run_command", {"CommandLine": "echo {} > " + hjson}, [self.app])["decision"], "deny")

        # Claim conflict -> ask
        conf = hpolicy.empty_config()
        hpolicy.create_room(conf, "eng", "internal", "sync")
        hpolicy.set_platform(conf, ag.NAME, rung="direct-read")
        hpolicy.approve(conf, "app", "eng", on=True)
        hpolicy.save_config(self.data, conf, "init", via="test")
        prof = dict(PROFILES, profiles=dict(PROFILES["profiles"],
                                            room={"plugins": [], "connectors": ["huddle:room:eng"]}))
        jdump(prof, os.path.join(self.data, "profiles.json"))
        pr = jload(os.path.join(self.data, "projects.json"))
        pr["projects"]["app"]["profiles"].append("room")
        jdump(pr, os.path.join(self.data, "projects.json"))
        target_file = os.path.join(self.app, "foo.py")
        with open(target_file, "w", encoding="utf-8") as f:
            f.write("x = 1\n")
        other_ident = hservice.Identity("claude-code", self.app, session="claude-sess-1")
        hservice.claim(self.cfg(), other_ident, "eng", "app/foo.py", note="editing foo")
        res = self._call("edit_file", {"Path": target_file}, [self.app], conv="ag-sess-2")
        self.assertEqual(res["decision"], "ask")
        self.assertIn("claimed", res["reason"])


if __name__ == "__main__":
    unittest.main()
