"""Context window: a default for every project, a per-project override, written as
Claude Code's autoCompactWindow in the project's .claude/settings.local.json."""

import contextlib
import io
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))
from ntk_pkg import adapters, config, engine, model  # noqa: E402
from test_core import Env, jdump, jload, slurp  # noqa: E402
from test_core import TestServer as _ServerBase  # noqa: E402


def quiet(fn, *a, **kw):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = fn(*a, **kw)
    return rc, buf.getvalue()


class TestWindowValues(unittest.TestCase):
    def test_norm_window(self):
        for v, want in (("auto", "auto"), (" AUTO ", "auto"), (1000000, 1000000), ("1m", 1000000),
                        ("400k", 400000), ("400000", 400000), ("0.5m", 500000), (100000, 100000)):
            self.assertEqual(model.norm_window(v), want, v)
        for v in (99999, 1000001, "2m", "big", "", None, True, 4.0e5, [], "-400k"):
            self.assertIsNone(model.norm_window(v), v)

    def test_fmt_window(self):
        self.assertEqual([model.fmt_window(v) for v in ("auto", 1000000, 400000, 123456, None)],
                         ["auto", "1M", "400k", "123456", "-"])

    def test_entry_round_trip(self):
        e = model.norm_entry({"profiles": ["py"], "context_window": "1m"})
        self.assertEqual(e["context_window"], 1000000)
        self.assertEqual(model.ser_entry(e)["context_window"], 1000000)
        self.assertNotIn("context_window", model.norm_entry({"profiles": [], "context_window": "huge"}))
        self.assertNotIn("context_window", model.ser_entry(model.norm_entry({"profiles": []})))

    def test_resolve_window(self):
        self.assertEqual(model.resolve_window(None, {}), (None, None))
        self.assertEqual(model.resolve_window("auto", {}), ("auto", "default"))
        self.assertEqual(model.resolve_window("auto", {"context_window": 1000000}), (1000000, "override"))
        self.assertEqual(model.resolve_window(None, {"context_window": 400000}), (400000, "override"))


class ContextEnv(Env):
    def setUp(self):
        super().setUp()
        self.cfg = config.load_config()
        self.app = os.path.join(self.root, "app")
        self.other = os.path.join(self.root, "other")

    def local(self, ap):
        return os.path.join(ap, ".claude", "settings.local.json")

    def window(self, ap):
        p = self.local(ap)
        return jload(p).get("autoCompactWindow", "<absent>") if os.path.exists(p) else "<no file>"

    def rows(self):
        return {r["path"]: r for r in engine.scan(self.cfg)["projects"]}


class TestUnmanaged(ContextEnv):
    def test_no_default_no_override_changes_nothing(self):
        r = self.rows()["app"]
        self.assertIsNone(r["context"]["desired"])
        self.assertFalse(r["context"]["change"])
        self.assertFalse(any("context" in d for d in r["drift"]))
        quiet(engine.apply_all, self.cfg)
        self.assertEqual(self.window(self.app), "<no file>")

    def test_hand_set_value_is_left_alone(self):
        os.makedirs(os.path.join(self.app, ".claude"))
        jdump({"autoCompactWindow": 300000}, self.local(self.app))
        r = self.rows()["app"]
        self.assertEqual(r["context"]["actual"], 300000)
        self.assertFalse(r["context"]["change"])
        quiet(engine.apply_all, self.cfg)
        self.assertEqual(self.window(self.app), 300000)


class TestDefaultAndOverride(ContextEnv):
    def test_default_writes_every_managed_project_and_keeps_other_keys(self):
        os.makedirs(os.path.join(self.app, ".claude"))
        with open(self.local(self.app), "w") as f:
            f.write('{\n    "enabledPlugins": {"a@x": true},\n    "permissions": {"allow": []}\n}\n')
        (rc, _), out = quiet(engine.context_default, self.cfg, "400k")
        self.assertEqual(rc, 0, out)
        self.assertEqual(jload(os.path.join(self.data, "profiles.json"))["default_context_window"], 400000)
        self.assertEqual(self.window(self.other), 400000)
        text = slurp(self.local(self.app))
        d = json.loads(text)
        self.assertEqual(d, {"enabledPlugins": {"a@x": True}, "permissions": {"allow": []}, "autoCompactWindow": 400000})
        self.assertTrue(text.startswith('{\n    "enabledPlugins"'))  # indent kept
        self.assertTrue(text.endswith("\n"))
        self.assertFalse(os.path.exists(self.local(os.path.join(self.root, "newone"))))  # no entry: untouched
        backups = [f for f in os.listdir(os.path.join(self.data, "backups")) if f.startswith("settings.local.")]
        self.assertEqual(len(backups), 1)  # app had a file; other's was created
        r = self.rows()["app"]
        self.assertEqual((r["context"]["source"], r["context"]["ours"], r["context"]["change"]), ("default", True, False))

    def test_override_beats_default(self):
        quiet(engine.context_default, self.cfg, "auto")
        rc, out = quiet(engine.set_context_window, self.cfg, "app", "1m")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.projects()["app"]["context_window"], 1000000)
        self.assertEqual(self.window(self.app), 1000000)
        self.assertEqual(self.window(self.other), "auto")
        self.assertEqual(self.rows()["app"]["context"]["source"], "override")
        rc, out = quiet(engine.set_context_window, self.cfg, "app", "default")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("context_window", self.projects()["app"])
        self.assertEqual(self.window(self.app), "auto")

    def test_override_without_default_manages_only_that_project(self):
        quiet(engine.set_context_window, self.cfg, "app", "1m")
        self.assertEqual(self.window(self.app), 1000000)
        self.assertEqual(self.window(self.other), "<no file>")

    def test_bad_values_and_no_entry_refused(self):
        self.assertEqual(quiet(engine.set_context_window, self.cfg, "app", "5m")[0], 2)
        self.assertEqual(quiet(engine.set_context_window, self.cfg, "newone", "1m")[0], 2)
        self.assertEqual(quiet(engine.context_default, self.cfg, "tiny")[0], (2, []))

    def test_dry_run_lists_context_changes_only_and_writes_nothing(self):
        before = slurp(os.path.join(self.data, "profiles.json"))
        rc, aff = engine.context_default(self.cfg, "1m", dry=True, out=lambda m: None)
        self.assertEqual(rc, 0)
        self.assertEqual(sorted(a["path"] for a in aff), ["app", "other"])
        for a in aff:
            self.assertEqual(a["changes"], ["context window unset->1M"])
        self.assertEqual(slurp(os.path.join(self.data, "profiles.json")), before)
        self.assertEqual(self.window(self.app), "<no file>")

    def test_outside_edit_is_drift_and_apply_restores(self):
        quiet(engine.context_default, self.cfg, "400k")
        jdump({"autoCompactWindow": 200000}, self.local(self.app))
        r = self.rows()["app"]
        self.assertEqual((r["context"]["ours"], r["context"]["change"]), (False, True))
        self.assertEqual(r["status"], "missing")  # still missing a@x/b@x; drift lists the window too
        self.assertTrue(any("context window is 200k, ntk wants 400k" in d for d in r["drift"]))
        rc, out = quiet(engine.do_apply, self.cfg, "app", dry=True)
        self.assertIn("would context autoCompactWindow: 200000 -> 400000", out)
        rc, out = quiet(engine.do_apply, self.cfg, "app", only=engine.CONTEXT_ONLY)
        self.assertIn("context window 200k -> 400k (was set outside ntk)", out)
        self.assertEqual(self.window(self.app), 400000)

    def test_default_off_removes_only_what_ntk_wrote(self):
        quiet(engine.context_default, self.cfg, "auto")
        jdump({"autoCompactWindow": 250000, "x": 1}, self.local(self.other))  # hand edit
        (rc, _), out = quiet(engine.context_default, self.cfg, "off")
        self.assertEqual(rc, 0, out)
        self.assertNotIn("default_context_window", jload(os.path.join(self.data, "profiles.json")))
        self.assertEqual(self.window(self.app), "<absent>")
        self.assertEqual(jload(self.local(self.other)), {"autoCompactWindow": 250000, "x": 1})

    def test_check_hook_reports_window_drift(self):
        quiet(engine.context_default, self.cfg, "400k")
        self.lists[self.app] = [{"id": "a@x", "enabled": True}, {"id": "b@x", "enabled": True}]
        jdump({"enabledPlugins": {"a@x": True, "b@x": True}, "autoCompactWindow": 1000000}, self.local(self.app))
        out = self.check(self.app)
        self.assertIn("context window 1M, profiles want 400k", out)

    def test_undo_reverts_override(self):
        quiet(engine.context_default, self.cfg, "auto")
        from ntk_pkg import history
        with history.recording(self.cfg, "context app 1m"):
            quiet(engine.set_context_window, self.cfg, "app", "1m")
        self.assertEqual(self.window(self.app), 1000000)
        quiet(engine.undo_change, self.cfg, None)
        self.assertEqual(self.window(self.app), "auto")

    def test_worktree_inherits_override(self):
        quiet(engine.set_context_window, self.cfg, "app", "1m")
        gd = os.path.join(self.app, ".git", "worktrees", "wt")
        os.makedirs(gd)
        with open(os.path.join(gd, "commondir"), "w") as f:
            f.write("../..\n")
        wt = os.path.join(self.root, "app-feature")
        os.makedirs(os.path.join(wt, ".claude"))
        with open(os.path.join(wt, ".git"), "w") as f:
            f.write("gitdir: %s\n" % gd)
        r = self.rows()["app-feature"]
        self.assertEqual((r["context"]["desired"], r["context"]["source"]), (1000000, "override"))
        quiet(engine.apply_all, self.cfg)
        self.assertEqual(self.window(wt), 1000000)

    def test_snapshot_table_has_context_column(self):
        quiet(engine.context_default, self.cfg, "auto")
        quiet(engine.set_context_window, self.cfg, "app", "1m")
        st = engine.scan(self.cfg)
        table = engine.render_table(st)
        self.assertIn("context", table.splitlines()[0])
        self.assertIn("1M*", table)
        self.assertEqual(st["context"], {"supported": True, "default": "auto", "env": None, "auto_overridden_by": {}})

    def test_env_override_reported(self):
        os.environ["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = "500000"
        self.assertEqual(engine.scan(self.cfg)["context"]["env"], "500000")

    def test_auto_falls_back_to_autocompact_per_model_values(self):
        # Claude Code: a local "auto" still uses modelSettings.<m>.autoCompactWindow
        # from the user settings; a token count beats it
        jdump({"modelSettings": {"claude-opus-5-5": {"autoCompactWindow": 200000, "effortLevel": "high"},
                                 "claude-sonnet-5-5": {"effortLevel": "medium"}}},
              os.path.join(self.t, "user-settings.json"))
        quiet(engine.context_default, self.cfg, "auto")
        st = engine.scan(self.cfg)
        self.assertEqual(st["context"]["auto_overridden_by"], {"claude-opus-5-5": 200000})
        quiet(engine.set_context_window, self.cfg, "app", "1m")
        rows = {r["path"]: r for r in engine.scan(self.cfg)["projects"]}
        self.assertEqual(rows["app"]["context"]["auto_overridden_by"], {})
        self.assertEqual(rows["other"]["context"]["auto_overridden_by"], {"claude-opus-5-5": 200000})
        quiet(engine.context_default, self.cfg, "400k")
        self.assertEqual(engine.scan(self.cfg)["context"]["auto_overridden_by"], {})


class TestContextServer(_ServerBase):
    def test_context_endpoints(self):
        code, r = self.req("POST", "/api/context-default", {"value": 400000, "dry_run": True})
        self.assertEqual(code, 200)
        self.assertEqual(sorted(a["path"] for a in r["affected"]), ["app", "other"])
        self.assertNotIn("state", r)
        code, r = self.req("POST", "/api/context-default", {"value": "auto"})
        self.assertEqual((code, r["ok"]), (200, True))
        self.assertEqual(r["state"]["context"]["default"], "auto")
        code, r = self.req("POST", "/api/context", {"path": "app", "value": 1000000})
        self.assertEqual((code, r["ok"]), (200, True))
        app = [p for p in r["state"]["projects"] if p["path"] == "app"][0]
        self.assertEqual(app["context"]["desired"], 1000000)
        self.assertEqual(r["state"]["history"][0]["label"], "context app 1000000 (console)")
        self.assertEqual(self.req("POST", "/api/context", {"path": "app", "value": "5m"})[0], 400)
        self.assertEqual(self.req("POST", "/api/context", {"path": "../x", "value": "auto"})[0], 400)
        self.assertEqual(self.req("POST", "/api/context-default", {"value": True})[0], 400)


del _ServerBase  # so its own tests aren't collected again here


class TestOtherAdaptersIgnoreIt(unittest.TestCase):
    def test_antigravity_plans_no_context_act(self):
        from ntk_pkg.adapters import antigravity
        row = {"plugins": [], "connectors": [], "context": {"change": True, "desired": 1000000,
                                                            "actual": None, "ours": False}}
        self.assertEqual(antigravity.plan_for(row), [])
        self.assertFalse(antigravity.AntigravityAdapter().supports_context_window)
        self.assertIsNone(antigravity.AntigravityAdapter().read_context_window(None, "/x"))
        self.assertTrue(adapters.primary().supports_context_window)


if __name__ == "__main__":
    unittest.main()
