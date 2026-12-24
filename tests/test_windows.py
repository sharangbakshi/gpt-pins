"""Windows contract tests with isolated files and no live chat access."""
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

SKILL = Path(__file__).resolve().parents[1] / "skills/gpt-pins"
PLUGIN = SKILL / "assets/marketplace/plugins/pinned-messages"
sys.path.insert(0, str(PLUGIN))
import server
import windows_runtime as windows
sys.path.pop(0)


class WindowsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "Test account Zürich"
        self.root.mkdir()
        env = patch.dict(os.environ, CODEX_HOME=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        spec = importlib.util.spec_from_file_location("manager", SKILL / "scripts/manage.py")
        self.manager = importlib.util.module_from_spec(spec)
        with patch.object(sys, "platform", "win32"):
            spec.loader.exec_module(self.manager)

    def test_app_update_and_missing_package(self):
        roots = [self.root / name for name in ("old", "new")]
        for root in roots:
            exe = root / "app/resources/codex.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
        with patch.object(windows, "_cli", None), patch.object(windows, "powershell",
                side_effect=[str(roots[0]), str(roots[1]), ""]) as cmd:
            first = windows.desktop_cli()
            self.assertEqual(first, roots[0] / "app/resources/codex.exe")
            first.unlink()
            self.assertEqual(windows.desktop_cli(), exe)
            exe.unlink()
            with self.assertRaises(FileNotFoundError):
                windows.desktop_cli()
            self.assertEqual(cmd.call_count, 3)

    def test_acl_change_is_not_cached(self):
        path = self.root / "pinned-messages/demo.sqlite3"
        path.parent.mkdir()
        path.touch()
        with patch.object(windows, "powershell", side_effect=["private", "unsafe"]):
            windows.ensure_private(path)
            with self.assertRaises(PermissionError):
                windows.ensure_private(path)

    def test_reject_storage_before_write(self):
        with patch.object(server,"WINDOWS",True), patch.object(server,"windows_runtime",windows,create=True), \
             patch.object(windows,"powershell",side_effect=OSError):
            with self.assertRaisesRegex(server.Unavailable,"storage"):
                with server.storage("account", create=True):
                    self.fail("An unverified database was opened")
            self.assertFalse(server.pin_path("account").exists())

    def test_no_shared_store_for_incomplete_sign_in(self):
        for account in ({"account": {"type":"chatgpt"},"userId":"u","requiresOpenaiAuth":False},
                        {"userId":"u","requiresOpenaiAuth":False}):
            with self.assertRaises(server.Unavailable):
                server.account_scope(lambda *_: account)

    def test_message_lookup_without_optional_search(self):
        def rpc(*args):
            raise server.ReaderError("search not supported")
        with self.assertRaisesRegex(server.Unavailable, "search"):
            server.perform(rpc, "demo", "pins_match", {"selection":"sample phrase"}, {})
        self.assertEqual(server.library("demo", {})["count"], 0)

    def test_windows_manifest_and_panels(self):
        manager = self.manager
        expected = manager.info(manager.ASSETS / "marketplace" / manager.MANIFEST)["version"]
        folder, service = manager.build(self.root, expected, None)
        self.assertIsNone(service)
        self.assertIsNone(manager.SERVICE)
        entry = folder / "marketplace" / manager.PLUGIN
        conf = manager.info(entry / ".mcp.json")["mcpServers"]["pinned-messages"]
        self.assertEqual(conf["command"], sys.executable)
        self.assertEqual(conf["args"], ["-I", "-B", "-X", "utf8", "./server.py"])
        with patch.object(server, "WINDOWS", True):
            for uri in server.URIS.values():
                page = server.dispatch("resources/read", {"uri":uri})["contents"][0]["text"]
                self.assertIn("Ctrl+V",page)
                self.assertIn("Ctrl+C",page)
                self.assertNotIn("⌘",page)
                self.assertNotIn("this Mac",page)

    def test_utf8_when_stdio_starts_as_cp1252(self):
        script = ("import runpy,sys;sys.stdout.reconfigure(encoding='cp1252');"
                  "sys.stdin.reconfigure(encoding='cp1252');runpy.run_path('server.py',run_name='__main__')")
        requests = [dict(jsonrpc="2.0", id=i, method="resources/read", params={"uri":uri})
                    for i,uri in enumerate(server.URIS.values(),1)]
        proc = subprocess.run([sys.executable,"-I","-B","-c",script],cwd=PLUGIN,encoding="utf-8",
                              capture_output=True,input="".join(json.dumps(r)+"\n" for r in requests),timeout=15)
        self.assertEqual(proc.returncode,0,proc.stderr)
        pages = [json.loads(line)["result"]["contents"][0]["text"] for line in proc.stdout.split("\n") if line]
        self.assertEqual(len(pages),2)
        self.assertTrue(all("Loading…" in page for page in pages))

    def test_shortcut_opt_in_and_removal(self):
        manager = self.manager
        target, _ = manager.build(self.root, "0.7.0", None, shortcut=True)
        plugin = target / "marketplace" / manager.PLUGIN
        self.assertTrue(windows.shortcut_enabled(plugin))
        self.assertTrue((plugin / "Shortcut.cs").is_file())
        self.assertTrue(manager.info(target / "receipt.json")["shortcut"])
        (plugin / ".mcp.json").unlink()
        self.assertFalse(windows.shortcut_enabled(plugin))

    def test_helper_only_starts_once_for_an_enabled_mcp_session(self):
        notification = '{"method":"notifications/initialized"}\n'
        probe = '{"method":"initialize","id":1}\n'
        for flag, requests, count in ((False, notification, 0), (True, probe, 0),
                                     (True, probe + notification * 2, 1)):
            argv = ["server.py", "--shortcut"] if flag else ["server.py"]
            with patch.object(server,"WINDOWS",True), patch.object(server,"windows_runtime",windows,create=True), \
                 patch.object(sys,"argv",argv), patch.object(sys,"stdin",io.StringIO(requests)), \
                 patch.object(sys,"stdout",io.StringIO()), patch.object(server.threading,"Thread") as thread:
                server.main()
                self.assertEqual(thread.call_count, count)
                if count:
                    thread.assert_called_with(target=windows.run_shortcut, args=(PLUGIN,), daemon=True)
                    thread.return_value.start.assert_called_once()

    def test_shortcut_cannot_save_after_account_switch(self):
        params = {"arguments": {"thread":"12345678-1234-1234-1234-123456789012",
                  "turn":"turn","id":"item","revision":"version"}, "_meta":{"expectedStore":"old"}}
        with patch.object(server,"reader"), patch.object(server,"account_scope",return_value="new"), \
             patch.object(server,"change") as save:
            result = server.tool_result("pins_save",params)["_meta"]["pins"]
            self.assertEqual(result["status"],"account")
            save.assert_not_called()

    def test_diagnose_when_installed_interpreter_was_removed(self):
        manager = self.manager
        with patch.object(manager, "inspect_install", return_value=(
                {"version":"0.6.0","python":str(self.root/"missing.exe")},True,
                {"version":"0.6.0","enabled":True})):
            (manager.CACHE/"0.6.0").mkdir(parents=True)
            with self.assertRaisesRegex(manager.Problem,"Python"):
                manager.verify()


if __name__ == "__main__":
    unittest.main()
