"""Per-user installer for the bundled GPT Pins skill. Requires Python 3.9+."""
import argparse
import fcntl
import hashlib
import json
import os
import platform
import plistlib
import pwd
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SKILL = Path(__file__).resolve().parents[1]
ASSETS = SKILL / "assets"
HOME = Path.home().resolve()
CODEX = Path(os.environ.get("CODEX_HOME") or HOME / ".codex").expanduser().resolve()
ROOT = CODEX / "gpt-pins"
MARKET = ROOT / "marketplace"
PLUGIN = Path("plugins/pinned-messages")
MANIFEST = PLUGIN / ".codex-plugin/plugin.json"
RECEIPT = ROOT / "receipt.json"
SERVICE = HOME / "Library/Services/Pin Codex Message.service"
EXECUTABLE = Path("Contents/MacOS/Pin Codex Message")
CACHE = CODEX / "plugins/cache/gpt-pins/pinned-messages"
ID = "pinned-messages@gpt-pins"
PYTHON = "/usr/bin/python3"
os.environ["CODEX_HOME"] = str(CODEX)


class Problem(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Problem(message)


def run(*argv, timeout=45, stdin=None):
    proc = subprocess.run(argv, text=True, input=stdin, capture_output=True, timeout=timeout)
    if proc.returncode:
        reason = proc.stderr.strip().splitlines()[-1:] or ["check failed"]
        raise Problem(f"{Path(argv[0]).name} failed ({proc.returncode}). {reason[0][:240]}")
    return proc.stdout.strip()


def cli(*args):
    return json.loads(run(desktop, "plugin", *args, "--json"))


def preflight(action):
    require(os.geteuid() != 0, "Run as the signed-in user, without sudo.")
    require(platform.system() == "Darwin" and platform.machine() == "arm64"
            and int(platform.mac_ver()[0].split('.')[0]) >= 14,
            "Requires native Apple silicon and macOS 14 or newer.")
    require(sys.version_info >= (3, 9), "Update Apple's Command Line Tools for Python 3.9+.")
    if action in ("install", "update"):
        run("/usr/bin/xcrun", "--find", "swiftc")
    rel = "ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
    for directory in (Path("/Applications"), HOME / "Applications"):
        executable = directory / rel
        if executable.is_file() and os.access(executable, os.X_OK):
            print("Desktop CLI:", run(executable, "--version"))
            return executable
    raise Problem("Install ChatGPT Desktop with Codex in Applications or ~/Applications.")


def info(path):
    return json.loads(path.read_text(encoding="utf-8"))


def version_number(version):
    require(isinstance(version, str) and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version),
            "Expected a numeric plugin release.")
    return tuple(map(int, version.split(".")))


def fingerprint(folder):
    """Protect any locally modified files, including additions, from replacement."""
    require(folder.is_dir() and not folder.is_symlink(), f"Missing or linked folder {folder.name}.")
    h = hashlib.sha256()
    for item in sorted(folder.rglob("*")):
        require(not item.is_symlink(), f"Unexpected link in {folder.name}.")
        if item.is_dir():
            continue
        require(item.is_file(), f"Unexpected file in {folder.name}.")
        if item.name == ".DS_Store":
            continue
        h.update(str(item.relative_to(folder)).encode() + b"\0")
        h.update(hashlib.sha256(item.read_bytes()).digest())
    return h.hexdigest()


def inventory():
    markets = [m for m in cli("marketplace", "list")["marketplaces"] if m["name"] == "gpt-pins"]
    for m in markets:
        require(m["marketplaceSource"]["sourceType"] == "local" and Path(m["root"]).resolve() == MARKET,
                "A different marketplace already uses gpt-pins. Nothing will be replaced.")
    installed = cli("list", "-m", "gpt-pins")["installed"]
    require(all(p["pluginId"] == ID for p in installed), "Another plugin shares this marketplace.")
    return bool(markets), installed[0] if installed else None


def inspect_install():
    for p in (ROOT, RECEIPT, SERVICE, CACHE, CACHE.parent):
        require(not p.is_symlink(), f"Refusing to change a symbolic link at {p.name}.")
    registered, plugin = inventory()
    if not RECEIPT.exists():
        require(not (ROOT.exists() or registered or plugin or SERVICE.exists()
                     or (CACHE.exists() and any(CACHE.iterdir()))),
                "An unmanaged setup or shortcut already exists. Leave it in place and resolve the conflict first.")
        require(not cli("list", "-m", "pins-local")["installed"],
                "A previous Pinned Messages plugin is installed. Keep it separate from this setup.")
        return None, False, None
    record = info(RECEIPT)
    require(record["id"] == ID and {p.name for p in ROOT.iterdir()} <= {"receipt.json","marketplace",".DS_Store"},
            "Unexpected files or ownership. Keep the existing folder for review.")
    version_number(record["version"])
    require(fingerprint(MARKET) == record["source"], "Managed marketplace changed locally. Review before replacing.")
    if SERVICE.exists():
        require(fingerprint(SERVICE) == record["service"], "Another version owns the shortcut. Review it first.")
    if CACHE.exists():
        for directory in CACHE.iterdir():
            if directory.name != ".DS_Store":
                require(directory.name == record["version"] and fingerprint(directory) == record["plugin"],
                        "Unexpected plugin cache contents. Review before replacing.")
    return record, registered, plugin


def verify_panel(version):
    folder = CACHE / version
    conf = info(folder / ".mcp.json")["mcpServers"]["pinned-messages"]
    require(conf["command"] == PYTHON and conf["args"] == ["-I","-B","./server.py"],
            "Unexpected plugin launch command.")
    def request(method, params):
        payload = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params))
        raw = run(PYTHON, "-I", "-B", folder / "server.py", stdin=payload+"\n")
        return json.loads(raw)["result"]
    require(request("initialize", {})["serverInfo"]["version"] == version, "Server version mismatch.")
    tools = {t["name"]:t for t in request("tools/list", {})["tools"]}
    require({"pins_save","pins_remove","pins_match","pins_version","pins_browse"} <= tools.keys(),
            "Incomplete MCP tool list.")
    for name, view in [("pins_library","global"),("pins_chat","thread")]:
        ui = tools[name]["_meta"]
        require(ui["openai/ui"]["entrypoints"] == [{"type":view}], "Missing panel entrypoint.")
        page = request("resources/read", {"uri":ui["ui"]["resourceUri"]})["contents"][0]["text"]
        require('data-view="'+view+'"' in page and 'id="reader"' in page, "Incomplete panel.")
    print("Both MCP panels and pin tools verified.")


def verify():
    record, registered, plugin = inspect_install()
    require(record and registered and plugin and plugin["enabled"], "Plugin missing or disabled. Repair with the installed release or a newer one.")
    version = record["version"]
    require(plugin["version"] == version and SERVICE.exists() and (CACHE / version).is_dir(), "Plugin or shortcut missing. Repair with the installed release or a newer one.")
    verify_panel(version)
    run("/usr/bin/codesign", "--verify", "--strict", SERVICE)
    status = run(SERVICE / EXECUTABLE, "--check")
    require(status in ("ok","account"), "Service could not reach the local Codex engine.")
    print("Shortcut signature and local engine verified.")
    if status == "account":
        print("Sign in to ChatGPT Desktop before using pins.")
    print("GPT Pins", version, "is installed. Use ⇧⌘K on selected Codex text.")


def register(bundle):
    # Never refresh the real user's Services registry from an isolated test home.
    if HOME == Path(pwd.getpwuid(os.getuid()).pw_dir).resolve():
        run(bundle / EXECUTABLE, "--register")
    else:
        print("Isolated home. Skipped macOS Services registration.")


def build(folder, version, repo):
    target = folder / "new"
    source = target / "marketplace"
    payload = fingerprint(ASSETS)
    shutil.copytree(ASSETS / "marketplace", source, ignore=shutil.ignore_patterns(".DS_Store","__pycache__"))
    print("Building the shortcut locally. The first build can take a minute.", flush=True)
    run("/bin/sh", ASSETS / "macOS/build.sh", folder, timeout=300)
    bundle = folder / SERVICE.name
    plist = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
    require(plist["CFBundleShortVersionString"] == version and plist["GPTPinsCodexHome"] == str(CODEX)
            and plist["NSServices"][0]["NSKeyEquivalent"]["default"] == "K",
            "Incompatible shortcut metadata.")
    record = dict(id=ID, version=version, source=fingerprint(source), plugin=fingerprint(source / PLUGIN),
                  service=fingerprint(bundle), repo=repo, payload=payload)
    (target / "receipt.json").write_text(json.dumps(record)+"\n")
    return target, bundle


def change(action, before, version, repo):
    record, registered, plugin = before
    uninstall = action == "uninstall"
    temp = Path(tempfile.mkdtemp(prefix=".gpt-pins-", dir=CODEX))
    backup = temp / "previous"
    old_service = temp / "previous.service"
    cleanup = True
    try:
        if not uninstall:
            target, bundle = build(temp, version, repo)
            SERVICE.parent.mkdir(parents=True, exist_ok=True)
        require(inspect_install() == before, "Setup changed during preparation. Retry.")
        require((uninstall and not SERVICE.exists()) or SERVICE.parent.stat().st_dev == temp.stat().st_dev,
                "Codex and Services must be on the same volume.")
        if record:
            shutil.copytree(ROOT, backup)
        if SERVICE.exists():
            shutil.copytree(SERVICE, old_service)
        try:
            if plugin:
                cli("remove", ID)
            if uninstall and registered:
                cli("marketplace", "remove", "gpt-pins")
            if record:
                ROOT.rename(temp / "retired")
            if SERVICE.exists():
                SERVICE.rename(temp / "retired.service")
            if uninstall:
                require(inventory() == (False, None), "Uninstall incomplete.")
                if old_service.exists():
                    register(old_service)
                print("Removed GPT Pins integration. Saved pins and the management skill were kept.")
            else:
                target.rename(ROOT)
                bundle.rename(SERVICE)
                if not registered:
                    cli("marketplace", "add", MARKET)
                cli("add", ID)
                verify()
                register(SERVICE)
                print("Reopen Pinned Messages. Restart Desktop after active tasks finish if needed.")
        except (Exception, KeyboardInterrupt):
            print("Change failed. Restoring previous integration.", file=sys.stderr)
            cleanup = False
            now_market, now_plugin = inventory()
            if now_plugin:
                cli("remove", ID)
            if now_market and not registered:
                cli("marketplace", "remove", "gpt-pins")
            if ROOT.exists():
                ROOT.rename(temp / "failed")
            if SERVICE.exists():
                SERVICE.rename(temp / "failed.service")
            if record:
                backup.rename(ROOT)
            if old_service.exists():
                old_service.rename(SERVICE)
            if registered and not now_market:
                cli("marketplace", "add", MARKET)
            if plugin:
                cli("add", ID)
            require(inspect_install() == before, "Could not verify restoration.")
            cleanup = True
            raise
    finally:
        if cleanup:
            shutil.rmtree(temp)
        else:
            print("Restoration incomplete. Recovery files retained at", temp, file=sys.stderr)


def manage(args):
    before = inspect_install()
    record, registered, plugin = before
    if args.action == "diagnose":
        if not record:
            print("GPT Pins is not installed. Run $gpt-pins install.")
            return
        if record.get("repo"):
            require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{0,38}/gpt-pins", record["repo"]), "Invalid release repository.")
            print("Release repository:", record["repo"])
        verify()
        return
    if args.action == "uninstall":
        if not record:
            print("Already uninstalled. Saved pins were kept.")
            return
        change(args.action, before, None, None)
        return
    version = info(ASSETS / "marketplace" / MANIFEST)["version"]
    number = version_number(version)
    repo = args.repo or (record or {}).get("repo")
    if repo:
        require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{0,38}/gpt-pins", repo), "Use OWNER/gpt-pins for --repo.")
    if record:
        require(not record.get("repo") or repo == record["repo"], "Release repository changed. Check the source.")
        require(number >= version_number(record["version"]), "This skill is older than the installed plugin.")
        if version == record["version"]:
            require(fingerprint(ASSETS) == record["payload"],
                    "This release was modified without changing its version.")
            if (registered and plugin and plugin["enabled"] and SERVICE.exists()
                    and (CACHE / version).is_dir()):
                verify()
                if repo and not record.get("repo"):
                    record["repo"] = repo
                    with tempfile.TemporaryDirectory(dir=CODEX) as temp:
                        receipt = Path(temp) / "receipt.json"
                        receipt.write_text(json.dumps(record)+"\n")
                        receipt.replace(RECEIPT)
                    print("Saved release repository for future updates.")
                print("Already at the bundled version. No reinstall needed.")
                return
    else:
        require(args.action == "install", "Run install before update.")
    change(args.action, before, version, repo)


def main():
    global desktop
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install","diagnose","update","uninstall"])
    parser.add_argument("--repo", help="Remember the user-provided GitHub OWNER/gpt-pins for future updates")
    args = parser.parse_args()
    os.umask(0o077)
    desktop = preflight(args.action)
    require(CODEX.is_dir(), "Open ChatGPT Desktop and set up Codex first.")
    handle = os.open(CODEX, os.O_RDONLY)
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manage(args)
    finally:
        os.close(handle)


if __name__ == "__main__":
    try:
        main()
    except (Problem, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        sys.exit(f"GPT Pins stopped. {error}")
