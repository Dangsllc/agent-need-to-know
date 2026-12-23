"""Huddle adapter (registration of the ntk-huddle server through `claude mcp`),
the CLI's human gate and the page routes. `claude` is never started: cc.run is
faked and writes what `claude mcp add/remove --scope local` would write."""
import contextlib
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import Env, jdump, jload  # noqa: E402

from ntk_pkg import adapters, cli, config, engine  # noqa: E402
from ntk_pkg.adapters import claude_code as cc  # noqa: E402
from ntk_pkg.adapters import huddle as hud  # noqa: E402
from ntk_pkg.huddle import cli as hcli  # noqa: E402
from ntk_pkg.huddle import page, policy, presence, service  # noqa: E402


class HuddleAdapterEnv(Env):
    def setUp(self):
        Env.setUp(self)
        p = jload(self.cfgfile and os.path.join(self.data, "profiles.json"))
        p["profiles"]["h"] = {"description": "fleet room", "plugins": [], "connectors": ["huddle:room:fleet"]}
        jdump(p, os.path.join(self.data, "profiles.json"))
        pr = jload(os.path.join(self.data, "projects.json"))
        pr["projects"]["app"]["profiles"].append("h")
        jdump(pr, os.path.join(self.data, "projects.json"))
        self.cfg = config.Config(self.root, self.data)
        conf = policy.empty_config()
        policy.create_room(conf, "fleet", "internal", "fleet coordination")
        policy.save_config(self.data, conf, "setup", via="test")
        self.app = os.path.join(self.root, "app")

    def _fake_run(self, cmd, cwd, timeout=60):
        self.cmds.append((cmd, cwd))
        if cmd[:3] == ["claude", "mcp", "add"]:
            name = cmd[3]
            envs = dict(cmd[i + 1].split("=", 1) for i, x in enumerate(cmd) if x == "-e")
            rest = cmd[cmd.index("--") + 1:]
            d = jload(self.cj)
            d.setdefault("projects", {}).setdefault(cwd, {}).setdefault("mcpServers", {})[name] = {
                "type": "stdio", "command": rest[0], "args": rest[1:], "env": envs}
            jdump(d, self.cj)
        elif cmd[:3] == ["claude", "mcp", "remove"]:
            d = jload(self.cj)
            d.get("projects", {}).get(cwd, {}).get("mcpServers", {}).pop(cmd[3], None)
            jdump(d, self.cj)

        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()

    def registered(self, path=None):
        return cc.local_mcp_server(cc.load_claude_json(), path or self.app, hud.SERVER)

    def human(self, action, **kw):
        return service.human_config(self.cfg, action, via="test", **kw)

    def row(self, rel="app"):
        st = engine.scan(self.cfg)
        return next(p for p in st["projects"] if p["path"] == rel)


class TestAdapter(HuddleAdapterEnv):
    def test_available_only_with_huddle_json(self):
        self.assertIn("huddle", [a.name for a in adapters.all()])
        os.remove(policy.config_path(self.data))
        self.assertNotIn("huddle", [a.name for a in adapters.all()])

    def test_grant_without_approval_is_pending_not_drift(self):
        r = self.row()
        c = next(c for c in r["connectors"] if c["name"] == "huddle:room:fleet")
        self.assertTrue(c["mixed"])
        self.assertFalse(any("huddle" in d for d in r["drift"]))
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        self.assertIsNone(self.registered())

    def test_approve_registers_and_unapprove_removes(self):
        self.human("approve", project="app", room="fleet")
        self.assertTrue(any("huddle" in d for d in self.row()["drift"]))
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        reg = self.registered()
        self.assertEqual(reg["env"], {"NTK_HUDDLE_PLATFORM": "claude-code"})
        self.assertEqual(reg["args"][-1], "huddle-mcp")
        self.assertFalse(any("huddle" in d for d in self.row()["drift"]))
        # a project without rooms never gets the server
        self.assertIsNone(self.registered(os.path.join(self.root, "other")))
        self.human("unapprove", project="app", room="fleet")
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        self.assertIsNone(self.registered())

    def test_profile_revocation_removes(self):
        self.human("approve", project="app", room="fleet")
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        pr = jload(os.path.join(self.data, "projects.json"))
        pr["projects"]["app"]["profiles"].remove("h")
        jdump(pr, os.path.join(self.data, "projects.json"))
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        self.assertIsNone(self.registered())

    def test_host_off_removes(self):
        self.human("approve", project="app", room="fleet")
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        self.human("platform", name="claude-code", rung="off")
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        self.assertIsNone(self.registered())

    def test_stale_registration_is_replaced(self):
        self.human("approve", project="app", room="fleet")
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        d = jload(self.cj)
        d["projects"][self.app]["mcpServers"][hud.SERVER]["args"] = ["/old/ntk.py", "huddle-mcp"]
        jdump(d, self.cj)
        self.assertTrue(any("huddle" in x for x in self.row()["drift"]))
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        self.assertNotEqual(self.registered()["args"][0], "/old/ntk.py")

    def test_locked_config_leaves_registrations(self):
        self.human("approve", project="app", room="fleet")
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        path = policy.config_path(self.data)
        d = jload(path)
        d["approvals"] = {}
        jdump(d, path)
        engine.do_apply(self.cfg, "app", out=lambda m: None)
        self.assertIsNotNone(self.registered())  # nothing is changed while locked
        r = self.row()
        self.assertTrue(any("huddle.json changed outside ntk" in n for n in r["tool_notes"]))

    def test_rooms_show_in_inbox(self):
        engine.scan(self.cfg)
        conf, _ = policy.load_config(self.data)
        policy.create_room(conf, "gtm", "public", "marketing")
        policy.save_config(self.data, conf, "room-create", via="test")
        st = engine.scan(self.cfg)
        self.assertIn("huddle:room:gtm", [c["id"] if isinstance(c, dict) else c for c in st["inbox"]["new"]])

    def test_undo_never_touches_huddle(self):
        self.human("approve", project="app", room="fleet")
        before = open(policy.config_path(self.data)).read()
        engine.profile_edit(self.cfg, "py", "add", "plugin", "z@x", out=lambda m: None)
        from ntk_pkg import history
        history.undo(self.cfg, out=lambda m: None) if hasattr(history, "undo") else None
        engine.undo_change(self.cfg, None, out=lambda m: None)
        self.assertEqual(open(policy.config_path(self.data)).read(), before)
        self.assertIsNone(policy.load_config(self.data)[1])


class TestCodexPlaceholder(HuddleAdapterEnv):
    def test_codex_ids_stay_unenforced(self):
        home = os.path.join(self.t, "codex-home")
        os.makedirs(home)
        os.environ["NTK_CODEX_HOME"] = home
        self.assertIn("codex", [a.name for a in adapters.all()])
        self.assertFalse(adapters.managed("codex:mcp:github"))
        des = engine._resolve({"p": {"plugins": [], "connectors": ["codex:mcp:github"], "deny_plugins": [],
                                     "deny_connectors": []}}, [], {"profiles": ["p"]})
        self.assertEqual([f["id"] for f in des["foreign"]], ["codex:mcp:github"])
        st = engine.scan(self.cfg)  # a scan with Codex present changes nothing
        self.assertIn("codex", [t["name"] for t in st["tools"]])
        del os.environ["NTK_CODEX_HOME"]
        self.assertNotIn("codex", [a.name for a in adapters.all()])


class TestCliGate(HuddleAdapterEnv):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = cli.main(list(argv))
        return rc, out.getvalue(), err.getvalue()

    def test_agent_shell_is_refused(self):
        rc, _, err = self.run_cli("huddle", "approve", "app", "fleet")
        self.assertEqual(rc, 2)
        self.assertIn("interactive terminal", err)
        self.assertEqual(policy.load_config(self.data)[0]["approvals"], {})
        rc, _, err = self.run_cli("huddle", "read", "fleet")
        self.assertEqual(rc, 2)

    def test_metadata_commands_run_anywhere(self):
        rc, out, _ = self.run_cli("huddle", "list")
        self.assertEqual(rc, 0)
        self.assertIn("waiting for your approval", out)
        self.assertEqual(self.run_cli("huddle", "verify")[0], 0)
        self.assertEqual(self.run_cli("huddle", "claims")[0], 0)

    def test_human_with_dialog(self):
        saved = (hcli.is_human, presence.available, presence.confirm)
        try:
            hcli.is_human = lambda: True
            presence.available = lambda: True
            presence.confirm = lambda what, detail="": False
            rc, _, err = self.run_cli("huddle", "approve", "app", "fleet", "--no-apply")
            self.assertEqual(rc, 2)
            self.assertIn("not confirmed", err)
            presence.confirm = lambda what, detail="": True
            rc, _, _ = self.run_cli("huddle", "approve", "app", "fleet", "--no-apply")
            self.assertEqual(rc, 0)
            self.assertEqual(policy.load_config(self.data)[0]["approvals"], {"app": ["fleet"]})
            log = [r for r in __import__("ntk_pkg.huddle.store", fromlist=["x"]).read_all(
                policy.config_log_path(self.data))]
            self.assertEqual(log[-1]["via"], "terminal")
        finally:
            hcli.is_human, presence.available, presence.confirm = saved

    def test_verify_fails_on_tamper(self):
        p = policy.config_path(self.data)
        d = jload(p)
        d["default_tier"] = "public"
        jdump(d, p)
        self.assertEqual(self.run_cli("huddle", "verify")[0], 1)


class TestPage(HuddleAdapterEnv):
    def test_state(self):
        st = page.state(self.cfg)
        self.assertEqual(st["pending"], {"app": ["fleet"]})
        self.assertEqual(st["room_tiers"], ["public", "internal", "client"])

    def test_actions_need_the_dialog(self):
        saved = (presence.available, presence.confirm)
        try:
            presence.available = lambda: False
            with self.assertRaisesRegex(policy.Refused, "terminal"):
                page.act(self.cfg, {"action": "approve", "project": "app", "room": "fleet"}, [])
            presence.available = lambda: True
            presence.confirm = lambda what, detail="": False
            with self.assertRaisesRegex(policy.Refused, "not confirmed"):
                page.act(self.cfg, {"action": "approve", "project": "app", "room": "fleet"}, [])
            seen = []
            presence.confirm = lambda what, detail="": seen.append(what) or True
            msgs = []
            page.act(self.cfg, {"action": "approve", "project": "app", "room": "fleet"}, msgs)
            self.assertEqual(seen, ["approve app in room fleet"])
            self.assertIsNotNone(self.registered())
        finally:
            presence.available, presence.confirm = saved

    def test_server_routes(self):
        import http.client
        import threading
        from ntk_pkg import server
        srv = server.http.server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(self.cfg, "tok"))
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            port = srv.server_address[1]

            def req(method, path, body=None, token="tok"):
                c = http.client.HTTPConnection("127.0.0.1", port)
                h = {"Host": "127.0.0.1", "Content-Type": "application/json"}
                if token:
                    h["X-Ntk-Token"] = token
                c.request(method, path, json.dumps(body) if body is not None else None, h)
                r = c.getresponse()
                return r.status, json.loads(r.read() or b"{}")
            self.assertEqual(req("GET", "/api/huddle", token=None)[0], 403)
            code, st = req("GET", "/api/huddle")
            self.assertEqual((code, st["pending"]), (200, {"app": ["fleet"]}))
            saved = (presence.available, presence.confirm)
            presence.available, presence.confirm = (lambda: True), (lambda what, detail="": False)
            try:
                code, r = req("POST", "/api/huddle", {"action": "approve", "project": "app", "room": "fleet"})
                self.assertEqual((code, r["ok"]), (200, False))
            finally:
                presence.available, presence.confirm = saved
            self.assertEqual(req("POST", "/api/huddle", {"action": "approve"}, token="bad")[0], 403)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
