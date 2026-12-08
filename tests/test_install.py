import importlib.util
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


REPO = Path(__file__).resolve().parents[1]


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sample_layout(main=False):
    lists = []
    for name in ("spaces", "agents"):
        content = {"mod": "sheet-side", "props": {"part": name}} if main else {"mod": name}
        lists.append({"type": "block", "id": name, "size": {"weight": 1}, "content": content})
    return {
        "id": "root", "type": "row", "background": "canvas", "children": [
            {"id": "sidebar", "type": "column", "size": {"px": 320}, "children": [
                {"id": "brand", "type": "block", "content": {"mod": "chrome"}},
                {"id": "sidebar-lists", "type": "column", "children": lists},
                {"id": "footer", "type": "block", "content": {"mod": "chrome", "props": {"footer": True}}},
            ]},
            {"id": "pane", "type": "block", "content": {"tab": "active"}},
        ],
    }


class InstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="herdr pack's ")
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.app = root / "app"
        self.codex = root / "codex"
        self.package = root / "distribution"
        self.source = self.package / "mods/agent-browser"
        self.source.mkdir(parents=True)
        self.script = self.package / "install.py"
        shutil.copyfile(REPO / "install.py", self.script)
        for file in ("bridge.py", "mod.json", "main.js", "model.js", "codex_adapter.py", "claude_adapter.py", "reply_state.py"):
            (self.source / file).write_text("{}" if file == "mod.json" else "v1\n")
        self.installed = self.app / "mods/agent-browser"
        self.hooks = self.codex / "hooks.json"
        self.output = self.app / "layouts/agent-browser.json"
        self.base = self.app / "layouts/agent-usage.json"
        self.shared = self.app / "shared.json"
        save(self.shared, {"layout": "agent-usage", "other": "keep"})
        save(self.base, sample_layout())

    def cli(self, *args, success=True):
        env = dict(os.environ, HOME=str(self.package.parent), HERDR_APP_HOME=str(self.app),
                   CODEX_HOME=str(self.codex), PYTHONDONTWRITEBYTECODE="1")
        result = subprocess.run([sys.executable, str(self.script), *args], capture_output=True,
                                text=True, env=env)
        if success:
            self.assertEqual(0, result.returncode, result.stderr)
        else:
            self.assertNotEqual(0, result.returncode)
        return result

    def test_clone_preserves_chrome_and_registers_a_single_quoted_command(self):
        config = {"description": "my policy", "hooks": {"Stop": [{"hooks": []}], "SessionStart": [
            {"matcher": "resume", "hooks": [{"type": "command", "command": "my own hook"}]},
        ]}}
        save(self.hooks, config)
        self.hooks.chmod(0o640)
        (self.source / "__pycache__").mkdir()
        (self.source / "__pycache__/main.pyc").write_bytes(b"cache")
        source_bytes = self.base.read_bytes()
        result = self.cli("--app-home", self.app, "--codex-home", self.codex)
        self.assertIn("layout.switch --name agent-browser", result.stdout)
        self.assertIn("/hooks", result.stdout)
        for file in ("main.js", "bridge.py", "mod.json", "model.js", "codex_adapter.py", "reply_state.py"):
            self.assertEqual((self.source / file).read_bytes(), (self.installed / file).read_bytes())
        self.assertFalse((self.installed / "__pycache__").exists())
        original = load(self.base)
        new = load(self.output)
        blocks = new["children"][0]["children"][1]["children"]
        self.assertEqual([{"mod": "agent-browser"}], [b["content"] for b in blocks])
        self.assertEqual("block", blocks[0]["type"])
        new["children"][0]["children"][1]["children"] = original["children"][0]["children"][1]["children"]
        self.assertEqual(original, new)
        self.assertEqual(source_bytes, self.base.read_bytes())
        self.assertEqual({"layout": "agent-usage", "other": "keep"}, load(self.shared))
        hooks = load(self.hooks)
        hook = hooks["hooks"]["SessionStart"].pop()
        self.assertEqual(["python3", str(self.installed.resolve() / "bridge.py"), "hook", "codex"],
                         shlex.split(hook["hooks"][0]["command"]))
        self.assertEqual("command", hook["hooks"][0]["type"])
        self.assertEqual(config, hooks)
        self.assertEqual(0o640, self.hooks.stat().st_mode & 0o777)
        hook_bytes = self.hooks.read_bytes()
        save(self.shared, {"layout": "agent-browser"})
        self.cli()
        self.assertEqual(hook_bytes, self.hooks.read_bytes())

    def test_main_is_default_and_a_collision_gets_an_unused_node_id(self):
        self.shared.unlink()
        data = sample_layout(main=True)
        data["children"][1]["id"] = "agent-browser"
        save(self.app / "layouts/main.json", data)
        self.cli("--no-codex-hook")
        block = load(self.output)["children"][0]["children"][1]["children"][0]
        self.assertEqual({"mod": "agent-browser"}, block["content"])
        self.assertNotEqual("agent-browser", block["id"])
        self.assertFalse(self.codex.exists())

    def test_unsupported_and_override(self):
        save(self.base, {"type": "block", "content": {"tab": "active"}})
        result = self.cli(success=False)
        self.assertIn("--layout main", result.stderr)
        self.assertFalse(self.installed.exists())
        self.assertFalse(self.hooks.exists())
        save(self.app / "layouts/main.json", sample_layout(main=True))
        self.cli("--layout", "main")
        self.assertTrue(self.output.exists())

    def test_upgrades_managed_files_and_preserves_extra_files(self):
        self.cli()
        (self.source / "main.js").write_text("v2")
        (self.installed / "personal.js").write_text("local")
        save(self.shared, {"layout": "agent-browser"})
        base = load(self.base)
        base["background"] = "custom"
        save(self.base, base)
        self.cli()
        self.assertEqual("v2", (self.installed / "main.js").read_text())
        self.assertEqual("local", (self.installed / "personal.js").read_text())
        self.assertEqual("custom", load(self.output)["background"])

    def test_existing_layout_or_mod_is_protected_before_any_install_changes(self):
        self.output.write_text("custom")
        self.assertIn(str(self.output), self.cli(success=False).stderr)
        self.assertFalse(self.installed.exists())
        self.assertFalse(self.hooks.exists())
        self.output.unlink()
        self.installed.mkdir(parents=True)
        (self.installed / "mine").write_text("hello")
        self.assertIn(str(self.installed), self.cli(success=False).stderr)
        self.assertFalse(self.output.exists())

    def test_upgrade_refuses_local_changes_and_malformed_hooks(self):
        self.cli()
        entry = self.installed / "main.js"
        entry.write_text("personal edits")
        (self.source / "bridge.py").write_text("upgrade")
        self.assertIn(str(entry), self.cli(success=False).stderr)
        self.assertEqual("v1\n", (self.installed / "bridge.py").read_text())
        entry.write_text("v1\n")
        self.output.write_text("manual layout edits")
        self.assertIn(str(self.output), self.cli(success=False).stderr)
        self.assertEqual("manual layout edits", self.output.read_text())
        self.output.unlink()
        self.hooks.write_text('{"hooks":{"SessionStart":"bad"}}')
        self.assertIn(str(self.hooks), self.cli(success=False).stderr)
        self.assertEqual("v1\n", (self.installed / "bridge.py").read_text())
        self.assertFalse(self.output.exists())

    def test_interrupted_first_install_can_be_retried_with_nested_assets(self):
        (self.source / "assets").mkdir()
        (self.source / "assets/icon.svg").write_text("<svg/>")
        spec = importlib.util.spec_from_file_location("temp_distribution", self.script)
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        replace = os.replace

        def interrupt(src, dest):
            if dest == self.hooks:
                raise OSError("write interrupted")
            return replace(src, dest)

        self.codex.mkdir()
        with patch.object(installer.os, "replace", side_effect=interrupt), self.assertRaises(OSError):
            installer.install(self.app, self.codex, None)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.hooks.exists())
        self.cli()
        self.assertEqual("<svg/>", (self.installed / "assets/icon.svg").read_text())

    def test_conflicting_node_with_invalid_id_has_actionable_error(self):
        layout = sample_layout()
        layout["children"][0]["children"][1]["children"][0]["id"] = ["spaces"]
        save(self.base, layout)
        result = self.cli(success=False)
        self.assertIn("--layout main", result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertFalse(self.installed.exists())

    def test_incomplete_distribution_requires_both_adapters(self):
        (self.source / "codex_adapter.py").unlink()
        result = self.cli(success=False)
        self.assertIn("codex_adapter.py", result.stderr)
        self.assertFalse(self.output.exists())

    def test_saved_clicks_seed_a_new_layout_once_and_only_for_surviving_nodes(self):
        base = sample_layout()
        base["children"].append({"id": "stack", "type": "stack", "active": "one", "children": [
            {"id": n, "type": "block", "content": {"mod": n}} for n in ("one", "two")
        ]})
        save(self.base, base)
        source_clicks = self.base.parent / ".state/agent-usage.json"
        clicks = {"file": base, "nodes": {
            "sidebar": {"size": {"px": 474.0}},
            "stack": {"active": "two"},
            "footer": {"hidden": True},
            "spaces": {"hidden": True, "size": {"px": 48}},
            "agents": {"hidden": True},
            "agent-browser": {"hidden": True},
        }}
        save(source_clicks, clicks)
        self.cli()
        initial = self.output.read_bytes()
        sidebar, pane, stack = load(self.output)["children"]
        self.assertEqual({"px": 474}, sidebar["size"])
        self.assertTrue(sidebar["children"][2]["hidden"])
        self.assertEqual("two", stack["active"])
        block = sidebar["children"][1]["children"][0]
        self.assertNotIn("hidden", block)
        self.assertEqual({"weight": 2}, block["size"])
        self.assertEqual(clicks, load(source_clicks))
        self.assertEqual(base, load(self.base))
        browser_clicks = source_clicks.with_name("agent-browser.json")
        save(browser_clicks, {"file": load(self.output), "nodes": {"sidebar": {"size": {"px": 400}}}})
        browser_bytes = browser_clicks.read_bytes()
        clicks["nodes"]["sidebar"]["size"] = {"px": 200}
        save(source_clicks, clicks)
        save(self.shared, {"layout": "agent-browser"})
        self.cli()
        self.assertEqual(initial, self.output.read_bytes())
        self.assertEqual(browser_bytes, browser_clicks.read_bytes())

    def test_stale_saved_state_loses_to_authored_fields_and_repurposed_or_moved_nodes(self):
        base = sample_layout()
        base["children"][1]["hidden"] = False
        state = {"file": base, "nodes": {
            "sidebar": {"size": {"px": 474.0}, "hidden": False},
            "footer": {"hidden": True}, "brand": {"hidden": True}, "pane": {"hidden": True},
        }}
        save(self.base.parent / ".state/agent-usage.json", state)
        base["children"][0]["size"] = {"px": 380}
        base["children"][0]["children"][2]["content"] = {"mod": "something-else"}
        base["children"].append(base["children"][0]["children"].pop(0))
        save(self.base, base)
        self.cli()
        sidebar, pane, brand = load(self.output)["children"]
        self.assertEqual({"px": 380}, sidebar["size"])
        self.assertNotIn("hidden", sidebar["children"][1])
        self.assertNotIn("hidden", brand)
        self.assertTrue(pane["hidden"])
        base["children"][1]["hidden"] = True
        base["children"][0]["size"] = {"px": 361}
        save(self.base, base)
        self.cli()
        self.assertEqual({"px": 361}, load(self.output)["children"][0]["size"])

    def test_other_layout_or_invalid_click_values_do_not_override_authored_geometry(self):
        state_dir = self.base.parent / ".state"
        base = sample_layout()
        save(state_dir / "main.json", {"file": base, "nodes": {"sidebar": {"size": {"px": 444}}}})
        save(state_dir / self.base.name, {"file": base, "nodes": {
            "sidebar": {"size": {"px": -30}, "hidden": "false"},
            "brand": {"content": {"mod": "other"}, "size": {"weight": True}},
        }})
        self.cli()
        new = load(self.output)
        sidebar = new["children"][0]
        self.assertEqual({"px": 320}, sidebar["size"])
        self.assertNotIn("hidden", sidebar)
        self.assertEqual(base["children"][0]["children"][0], sidebar["children"][0])

    def test_explicit_new_base_uses_its_own_settings_and_upgrade_keeps_the_original_base(self):
        main = self.base.with_name("main.json")
        save(main, sample_layout(main=True))
        for path, px in [(self.base, 474), (main, 306)]:
            save(path.parent / ".state" / path.name,
                 {"file": load(path), "nodes": {"sidebar": {"size": {"px": px}}}})
        self.cli()
        save(self.shared, {"layout": "main"})
        self.cli()
        self.assertEqual({"px": 474}, load(self.output)["children"][0]["size"])
        self.cli("--layout", "main")
        self.assertEqual({"px": 306}, load(self.output)["children"][0]["size"])

    def test_stale_stack_selection_cannot_select_a_replacement_panel_with_the_same_id(self):
        base = sample_layout()
        base["children"].append({"id": "stack", "type": "stack", "active": "one", "children": [
            {"id": n, "type": "block", "content": {"mod": n}} for n in ("one", "two")
        ]})
        save(self.base.parent / ".state/agent-usage.json",
             {"file": base, "nodes": {"stack": {"active": "two"}}})
        base["children"][-1]["children"][1]["content"] = {"mod": "new-panel"}
        save(self.base, base)
        self.cli()
        self.assertEqual("one", load(self.output)["children"][-1]["active"])
