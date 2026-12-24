"""Test a release through the Skill Installer, native CLI, MCP and optional Mac service.

Run with python3 -B tests/lifecycle.py on Windows or Apple silicon. GitHub transport is
replaced by local ZIP bytes. Every mutation targets a disposable home.
"""
import importlib.util
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = Path(os.environ.get("CODEX_HOME") or Path.home()/".codex") / "skills/.system/skill-installer/scripts"
REPO = "example/gpt-pins"
WINDOWS = sys.platform == "win32"
PYTHON = sys.executable if WINDOWS else "/usr/bin/python3"
CURRENT = json.loads((ROOT / "skills/gpt-pins/assets/marketplace/plugins/pinned-messages/"
                      ".codex-plugin/plugin.json").read_text(encoding="utf-8"))["version"]
_base, _patch = CURRENT.rsplit(".", 1)
NEXT = f"{_base}.{int(_patch)+1}"


def package(version, broken=False):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for f in (ROOT / "skills").rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts and f.name != ".DS_Store":
                raw = f.read_bytes().replace(CURRENT.encode(),version.encode())
                if broken and f.name == "panel.html":
                    raw = b"<html>broken panel fixture</html>"
                archive.writestr("gpt-pins-main/"+f.relative_to(ROOT).as_posix(), raw)
    return buf.getvalue()


def stage(dest, version=CURRENT, broken=False):
    sys.path.insert(0, str(INSTALLER))
    spec = importlib.util.spec_from_file_location("installer", INSTALLER / "install-skill-from-github.py")
    installer = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = installer
    spec.loader.exec_module(installer)
    with patch.object(installer, "_request", return_value=package(version, broken)) as request:
        code = installer.main(["--url",f"https://github.com/{REPO}/tree/main/skills/gpt-pins",
                               "--method","download","--dest",str(dest)])
        request.assert_called_once_with(f"https://codeload.github.com/{REPO}/zip/main")
        assert code == 0
    return dest/"gpt-pins/scripts/manage.py"


def test(root):
    home = root/"Test Home Zürich"
    codex = home/".codex"
    codex.mkdir(parents=True)
    env = dict(HOME=str(home),CODEX_HOME=str(codex),TMPDIR=str(root),LANG="en_US.UTF-8",
               PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    if WINDOWS:
        for key in ("SystemRoot", "WINDIR", "ComSpec", "PATHEXT", "PATH", "PROCESSOR_ARCHITECTURE"):
            if key in os.environ:
                env[key] = os.environ[key]
        env.update(USERPROFILE=str(home), TEMP=str(root), TMP=str(root),
                   LOCALAPPDATA=str(home/"Local"), APPDATA=str(home/"Roaming"))
    config = codex/"config.toml"
    original = '# an unrelated setting\ncheck_for_update_on_startup = false\n'
    config.write_text(original)
    tool = stage(codex/"skills")
    db = codex/"pinned-messages/sample.sqlite3"
    db.parent.mkdir()
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE pins (text TEXT)")
    con.execute("INSERT INTO pins VALUES ('fixture pin')")
    con.commit()
    con.close()
    baseline = db.read_bytes()
    plugin = codex/"plugins/cache/gpt-pins/pinned-messages"
    service = home/"Library/Services/Pin Codex Message.service"
    receipt = codex/"gpt-pins/receipt.json"

    def call(action, script=tool, failure=None, repo=REPO, shortcut=None):
        args = [PYTHON,"-I","-B","-X","utf8",str(script),action]
        if shortcut is not None:
            args.append("--shortcut" if shortcut else "--no-shortcut")
        if repo and action in ("install","update"):
            args.extend(["--repo",repo])
        result = subprocess.run(args,env=env,cwd=root,encoding="utf-8",capture_output=True,timeout=360)
        log = result.stdout + result.stderr
        print(action,log.strip(),flush=True)
        assert (result.returncode != 0) == bool(failure), log
        if failure:
            assert failure in log
        assert db.read_bytes() == baseline and original.strip() in config.read_text()
        return log

    call("diagnose")
    call("update", failure="Run install")
    conflict = codex/"gpt-pins" if WINDOWS else service
    conflict.mkdir(parents=True)
    call("install", failure="unmanaged")
    assert conflict.is_dir() and not receipt.exists()
    conflict.rmdir()
    call("install", repo=None)
    assert service.is_dir() == (not WINDOWS)
    if WINDOWS:
        conf = json.loads((plugin/CURRENT/".mcp.json").read_text())["mcpServers"]["pinned-messages"]
        assert Path(conf["command"]) == Path(PYTHON)
        assert conf["args"] == ["-I", "-B", "-X", "utf8", "./server.py"]
    assert json.loads(receipt.read_text())["repo"] is None
    if WINDOWS:
        def active(version):
            manifest = json.loads((plugin/version/".mcp.json").read_text(encoding="utf-8"))
            enabled = "--shortcut" in manifest["mcpServers"]["pinned-messages"]["args"]
            assert json.loads(receipt.read_text())["shortcut"] == enabled
            return enabled
        assert "helper compiled" in call("install", shortcut=True)
        assert active(CURRENT)
        call("install", shortcut=False)
        assert not active(CURRENT)
        call("install", shortcut=True)
    call("update")
    assert json.loads(receipt.read_text())["repo"] == REPO
    call("update",repo="different/gpt-pins",failure="repository changed")
    assert (plugin/CURRENT/".mcp.json").exists()
    stamp = receipt.stat().st_ino
    assert "Already at" in call("install")
    assert receipt.stat().st_ino == stamp
    call("diagnose")
    (plugin/CURRENT).rename(root/"missing-cache")
    call("install")
    assert (plugin/CURRENT/".mcp.json").is_file()
    unrelated = (plugin/CURRENT if WINDOWS else service)/"unmanaged"
    unrelated.write_text("unrelated edit")
    call("uninstall",failure="Unexpected plugin cache" if WINDOWS else "Another version owns")
    assert unrelated.read_text() == "unrelated edit"
    unrelated.unlink()
    call("update", stage(root/"broken",NEXT,True), failure="Incomplete panel")
    assert json.loads(receipt.read_text())["version"] == CURRENT
    if WINDOWS:
        assert active(CURRENT)
    call("diagnose")
    call("update", stage(root/"next",NEXT))
    assert (plugin/NEXT/"server.py").is_file() and not (plugin/CURRENT).exists()
    if WINDOWS:
        assert active(NEXT)
    call("update", failure="older")
    call("diagnose")
    call("uninstall")
    assert not service.exists() and not receipt.exists() and tool.is_file()
    assert "gpt-pins" not in config.read_text()
    call("uninstall")
    print("Lifecycle passed, including failed upgrade rollback and pin preservation.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="gpt-pins-lifecycle-") as tmp:
        test(Path(tmp).resolve())
