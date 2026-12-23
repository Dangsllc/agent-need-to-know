"""Huddle seats for the Antigravity app: registration in a fake mcp_config.json and
the deny rules that keep each seat to one Antigravity project. Nothing under the
real ~/.gemini is read or written (NTK_GEMINI_HOME, set by test_core.Env)."""
import json
import os
import shutil
import stat
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_core import jdump, jload, slurp  # noqa: E402
from test_huddle_adapter import HuddleAdapterEnv  # noqa: E402

from ntk_pkg import engine  # noqa: E402
from ntk_pkg.adapters import antigravity as ag  # noqa: E402
from ntk_pkg.adapters import antigravity_seat as seat  # noqa: E402

TOKEN = "SECRET-TOKEN-seat-4410"


class TestSeat(HuddleAdapterEnv):
    def setUp(self):
        HuddleAdapterEnv.setUp(self)
        self._ag = (ag.fetch_plugin_list, ag.run)
        ag.fetch_plugin_list = lambda p: []
        ag.run = self._fake_run
        self.cdir = os.path.join(os.environ["NTK_GEMINI_HOME"], "config")
        self.mcp = os.path.join(self.cdir, "mcp_config.json")
        self.other = os.path.join(self.root, "other")
        self.servers = {"memory": {"command": "x", "env": {"TOKEN": TOKEN}, "disabled": False}}
        os.makedirs(os.path.join(self.cdir, "projects"))
        jdump({"mcpServers": self.servers, "extra": 1}, self.mcp)
        os.chmod(self.mcp, 0o600)
        self.project("solo", [self.app])
        self.project("both", [self.app, self.other])
        self.project("cli", [])
        self.rule = "mcp(%s/*)" % seat.seat_name(self.app)
        self.msgs = []

    def tearDown(self):
        ag.fetch_plugin_list, ag.run = self._ag
        HuddleAdapterEnv.tearDown(self)

    def project(self, pid, folders):
        jdump({"id": pid, "name": pid, "keep": pid,
               "projectResources": {"resources": [{"folderUri": "file://" + f} for f in folders]}},
              os.path.join(self.cdir, "projects", pid + ".json"))

    def deny(self, pid):
        return next(p["deny"] for p in ag.read_projects() if p["id"] == pid)

    def apply(self):
        return engine.do_apply(self.cfg, "app", out=self.msgs.append)

    def planned(self):
        return [a["item"] for a in engine.A().plan(self.row())]

    def on(self):
        self.human("approve", project="app", room="fleet")
        self.human("platform", name="antigravity", rung="direct-read", note="test")
        self.apply()

    def test_needs_both_the_approval_and_the_gate(self):
        self.human("approve", project="app", room="fleet")
        self.apply()
        self.assertIsNone(seat.registered(self.app))  # still via-hub
        self.human("platform", name="antigravity", rung="direct-read", note="test")
        self.human("unapprove", project="app", room="fleet")
        self.apply()
        self.assertIsNone(seat.registered(self.app))

    def test_register_scope_and_preserve(self):
        self.on()
        e = seat.registered(self.app)
        self.assertEqual(e["env"]["NTK_HUDDLE_FOLDER"], self.app)
        self.assertTrue(os.path.isabs(e["command"]))
        d = jload(self.mcp)
        self.assertEqual((d["mcpServers"]["memory"], d["extra"]), (self.servers["memory"], 1))
        self.assertEqual(stat.S_IMODE(os.stat(self.mcp).st_mode), 0o600)
        self.assertNotIn(self.rule, self.deny("solo"))
        self.assertIn(self.rule, self.deny("both"))
        self.assertIn(self.rule, self.deny("cli"))
        self.assertEqual(jload(os.path.join(self.cdir, "projects", "both.json"))["keep"], "both")
        self.assertIsNone(seat.problem(self.app))
        # settled: nothing left to do, and no profile ever sees the server
        self.assertNotIn("huddle:antigravity-seat", self.planned())
        self.assertFalse(any("ntk-huddle" in s for s in ag.known_servers()))

    def test_no_token_leaves_the_file(self):
        self.on()
        self.assertNotIn(TOKEN, "\n".join(self.msgs))
        for base, _, files in os.walk(self.data):
            for f in files:
                with open(os.path.join(base, f), errors="replace") as fh:
                    self.assertNotIn(TOKEN, fh.read(), f)

    def test_removed_with_the_gate(self):
        before = jload(self.mcp)
        self.on()
        self.human("platform", name="antigravity", rung="off")
        self.apply()
        self.assertEqual(jload(self.mcp), before)
        self.assertNotIn(self.rule, self.deny("both") + self.deny("cli"))
        self.assertIsNotNone(self.registered())  # Claude Code's own registration stays

    def test_new_project_closes_the_seat_until_apply(self):
        self.on()
        self.project("later", [self.other])
        self.assertIn("later", seat.problem(self.app))
        self.assertIn("huddle:antigravity-seat", self.planned())
        self.apply()
        self.assertIsNone(seat.problem(self.app))

    def test_no_seat_without_a_single_folder_project(self):
        os.remove(os.path.join(self.cdir, "projects", "solo.json"))
        self.on()
        self.assertIsNone(seat.registered(self.app))
        self.assertTrue(any("only this folder" in m for m in self.msgs))

    def test_a_project_that_cannot_be_denied_stops_it(self):
        jdump({"id": "odd", "permissionGrants": []}, os.path.join(self.cdir, "projects", "odd.json"))
        self.on()
        self.assertIsNone(seat.registered(self.app))
        self.assertTrue(seat.problem(self.app))

    def test_list_shows_seats(self):
        import contextlib
        import io
        from ntk_pkg import cli

        def listing():
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                cli.main(["huddle", "list"])
            return out.getvalue()
        self.assertNotIn("Antigravity seats", listing())
        self.on()
        self.assertIn("ready (%s)" % seat.seat_name(self.app), listing())
        self.project("later", [self.other])
        self.assertIn("can reach this seat", listing())

    def test_setup_commands(self):
        """The setup a user types, start to finish, from no huddle at all."""
        import contextlib
        import io
        from ntk_pkg import cli
        from ntk_pkg.huddle import cli as hcli, policy, presence
        for p in (policy.config_path(self.data), policy.config_log_path(self.data)):
            os.remove(p)
        saved = (hcli.is_human, presence.available, presence.confirm)
        hcli.is_human, presence.available, presence.confirm = (lambda: True), (lambda: True), (lambda w, d="": True)
        try:
            for cmd in (["huddle", "room", "create", "rote-build", "--tier", "internal", "--purpose", "coordination"],
                        ["profile-new", "huddle-rote", "--description", "Rote room"],
                        ["profile", "huddle-rote", "add", "connector", "huddle:room:rote-build", "--no-apply"],
                        ["attach", "app", "huddle-rote", "--no-apply"],
                        ["huddle", "platform", "antigravity", "--rung", "direct-read", "--note", "try the room"],
                        ["huddle", "approve", "app", "rote-build"], ["huddle", "list"]):
                out = io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                    self.assertEqual(cli.main(cmd), 0, (cmd, out.getvalue()))
        finally:
            hcli.is_human, presence.available, presence.confirm = saved
        self.assertIn("ready (%s)" % seat.seat_name(self.app), out.getvalue())
        self.assertIsNotNone(self.registered())

    def test_unreadable_config_is_left_alone(self):
        with open(self.mcp, "w") as f:
            f.write("{ not json " + TOKEN)
        self.on()
        self.assertEqual(slurp(self.mcp), "{ not json " + TOKEN)
        self.assertNotIn(TOKEN, "\n".join(self.msgs))

    def test_symlinked_config_stays_a_link(self):
        real = os.path.join(self.t, "real.json")
        os.rename(self.mcp, real)
        os.symlink(real, self.mcp)
        self.on()
        self.assertTrue(os.path.islink(self.mcp))
        self.assertIsNotNone(seat.registered(self.app))

    @unittest.skipUnless(shutil.which("cc") and os.name == "posix", "needs a C compiler for the stand-in parent")
    def test_real_server_started_the_way_the_app_does(self):
        """The registered command, from `/`, under a parent named language_server."""
        self.on()
        self.human("platform", name="antigravity", rung="direct-probation", note="test")
        src, exe = os.path.join(self.t, "p.c"), os.path.join(self.t, "language_server")
        with open(src, "w") as f:
            f.write("#include <unistd.h>\n#include <sys/wait.h>\n"
                    "int main(int c,char**v){pid_t p=fork();if(!p){execv(v[1],v+1);_exit(9);}"
                    "int s;waitpid(p,&s,0);return 0;}\n")
        subprocess.run(["cc", "-o", exe, src], check=True, capture_output=True)
        e = seat.registered(self.app)
        env = {"PATH": "/usr/bin:/bin", "HOME": self.t, "NTK_GEMINI_HOME": os.environ["NTK_GEMINI_HOME"]}
        env.update(e["env"])

        def run(parent, calls):
            reqs = "".join(json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                       "params": {"name": n, "arguments": a}}) + "\n"
                           for i, (n, a) in enumerate(calls))
            r = subprocess.run(parent + [e["command"]] + e["args"], input=reqs, capture_output=True, text=True,
                               cwd="/", env=env, timeout=30)
            return [json.loads(json.loads(x)["result"]["content"][0]["text"]) for x in r.stdout.splitlines()]
        who, rooms, posted = run([exe], [("huddle_whoami", {}), ("huddle_rooms", {}), (
            "huddle_post", {"room": "fleet", "kind": "status", "body": "hello from the seat"})])
        self.assertEqual((who["platform"], who["folder"], who["identity"], who["seat_problem"]),
                         ("antigravity", "app", "verified", None))
        self.assertEqual([r["room"] for r in rooms["rooms"]], ["fleet"])
        self.assertEqual(posted["status"], "held")
        # the same command from any other parent gets nothing
        self.assertIn("refused", run([], [("huddle_rooms", {})])[0])


if __name__ == "__main__":
    unittest.main()
