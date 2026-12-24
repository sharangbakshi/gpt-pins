"""Test the local release through the real Skill Installer, CLI, MCP and Swift service.

Run with python3 -B tests/lifecycle.py on Apple silicon. GitHub transport is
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


def package(version, broken=False):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for f in (ROOT / "skills").rglob("*"):
            if f.is_file() and "__pycache__" not in f.parts and f.name != ".DS_Store":
                raw = f.read_bytes().replace(b'0.5.0',version.encode())
                if broken and f.name == "panel.html":
                    raw = b"<html>broken panel fixture</html>"
                archive.writestr("gpt-pins-main/"+str(f.relative_to(ROOT)), raw)
    return buf.getvalue()


def stage(dest, version="0.5.0", broken=False):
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
    home = root/"Test Home"
    codex = home/".codex"
    codex.mkdir(parents=True)
    env = dict(HOME=str(home),CODEX_HOME=str(codex),TMPDIR=str(root),LANG="en_US.UTF-8",
               PATH="/usr/bin:/bin:/usr/sbin:/sbin")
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

    def call(action, script=tool, failure=None, repo=REPO):
        args = ["/usr/bin/python3","-I","-B",str(script),action]
        if repo and action in ("install","update"):
            args.extend(["--repo",repo])
        result = subprocess.run(args,env=env,cwd=root,text=True,capture_output=True,timeout=360)
        log = result.stdout + result.stderr
        print(action,log.strip(),flush=True)
        assert (result.returncode != 0) == bool(failure), log
        if failure:
            assert failure in log
        assert db.read_bytes() == baseline and original.strip() in config.read_text()
        return log

    call("diagnose")
    call("update", failure="Run install")
    service.mkdir(parents=True)
    call("install", failure="unmanaged")
    assert service.is_dir() and not receipt.exists()
    service.rmdir()
    call("install", repo=None)
    assert service.is_dir()
    assert json.loads(receipt.read_text())["repo"] is None
    call("update")
    assert json.loads(receipt.read_text())["repo"] == REPO
    call("update",repo="different/gpt-pins",failure="repository changed")
    assert (plugin/"0.5.0/.mcp.json").exists()
    stamp = service.stat().st_ino
    assert "Already at" in call("install")
    assert service.stat().st_ino == stamp
    call("diagnose")
    (plugin/"0.5.0").rename(root/"missing-cache")
    call("install")
    assert (plugin/"0.5.0/.mcp.json").is_file()
    (service/"unmanaged").write_text("unrelated edit")
    call("uninstall",failure="Another version owns")
    assert (service/"unmanaged").read_text() == "unrelated edit"
    (service/"unmanaged").unlink()
    call("update", stage(root/"broken","0.5.1",True), failure="Incomplete panel")
    assert json.loads(receipt.read_text())["version"] == "0.5.0"
    call("diagnose")
    call("update", stage(root/"next","0.5.1"))
    assert (plugin/"0.5.1/server.py").is_file() and not (plugin/"0.5.0").exists()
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
