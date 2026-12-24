"""Per-user installer for the bundled GPT Pins skill. Requires Python 3.9+."""
import argparse
import contextlib
import hashlib
import json
import os
import platform
import plistlib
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
WINDOWS = sys.platform == "win32"
if WINDOWS:
    sys.path.insert(0, str(ASSETS / "marketplace" / PLUGIN))
    import windows_runtime
    sys.path.pop(0)
SERVICE = None if WINDOWS else HOME / "Library/Services/Pin Codex Message.service"
EXECUTABLE = Path("Contents/MacOS/Pin Codex Message")
CACHE = CODEX / "plugins/cache/gpt-pins/pinned-messages"
ID = "pinned-messages@gpt-pins"
PYTHON = sys.executable if WINDOWS else "/usr/bin/python3"
SERVER_ARGS = ["-I", "-B", "-X", "utf8", "./server.py"] if WINDOWS else ["-I", "-B", "./server.py"]
os.environ["CODEX_HOME"] = str(CODEX)


class Problem(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Problem(message)


def run(*argv, timeout=45, stdin=None, cwd=None):
    proc = subprocess.run(argv, encoding="utf-8", input=stdin, capture_output=True, timeout=timeout, cwd=cwd,
                          creationflags=subprocess.CREATE_NO_WINDOW if WINDOWS else 0)
    if proc.returncode:
        reason = proc.stderr.strip().splitlines()[-1:] or ["check failed"]
        raise Problem(f"{Path(argv[0]).name} failed ({proc.returncode}). {reason[0][:240]}")
    return proc.stdout.strip()


def cli(*args):
    return json.loads(run(desktop, "plugin", *args, "--json"))


def preflight(action):
    if WINDOWS:
        require(sys.version_info >= (3, 9) and sys.maxsize > 2**32 and sys.getwindowsversion().build >= 22000,
                "Use 64-bit Python 3.9+ on Windows 11.")
        require(Path(PYTHON).is_absolute() and Path(PYTHON).is_file(), "Install a persistent native Python runtime.")
        run(PYTHON, "-I", "-B", "-X", "utf8", "-c", "import sqlite3")
        executable = windows_runtime.desktop_cli()
        print("Desktop CLI:", run(executable, "--version"))
        return executable
    require(platform.system() == "Darwin", "Use the native Windows agent in PowerShell (outside WSL) or macOS.")
    require(os.geteuid() != 0, "Run as the signed-in user, without sudo.")
    require(platform.machine() == "arm64"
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


def linked(path):
    return path.is_symlink() or (WINDOWS and windows_runtime.is_link(path))


def fingerprint(folder):
    """Protect any locally modified files, including additions, from replacement."""
    require(folder.is_dir() and not linked(folder), f"Missing or linked folder {folder.name}.")
    h = hashlib.sha256()
    for item in sorted(folder.rglob("*")):
        require(not linked(item), f"Unexpected link in {folder.name}.")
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
    paths = (ROOT, RECEIPT, CACHE, CACHE.parent, CACHE.parent.parent, CODEX / "plugins")
    for p in paths + ((SERVICE,) if SERVICE else ()):
        require(not linked(p), f"Refusing to change a symbolic link at {p.name}.")
    registered, plugin = inventory()
    if not RECEIPT.exists():
        require(not (ROOT.exists() or registered or plugin or (SERVICE and SERVICE.exists())
                     or (CACHE.exists() and any(CACHE.iterdir()))),
                "An unmanaged setup or shortcut already exists. Leave it in place and resolve the conflict first.")
        require(not cli("list", "-m", "pins-local")["installed"],
                "A previous Pinned Messages plugin is installed. Keep it separate from this setup.")
        return None, False, None
    record = info(RECEIPT)
    require(record["id"] == ID and {p.name for p in ROOT.iterdir()} <= {"receipt.json","marketplace",".DS_Store"},
            "Unexpected files or ownership. Keep the existing folder for review.")
    require(record.get("platform", "macOS") == ("windows" if WINDOWS else "macOS"),
            "This setup belongs to another platform. Use a separate native Codex home.")
    version_number(record["version"])
    require(fingerprint(MARKET) == record["source"], "Managed marketplace changed locally. Review before replacing.")
    if SERVICE and SERVICE.exists():
        require(fingerprint(SERVICE) == record["service"], "Another version owns the shortcut. Review it first.")
    if CACHE.exists():
        for directory in CACHE.iterdir():
            if directory.name != ".DS_Store":
                require(directory.name == record["version"] and fingerprint(directory) == record["plugin"],
                        "Unexpected plugin cache contents. Review before replacing.")
    return record, registered, plugin


def server_args(shortcut):
    return SERVER_ARGS + (["--shortcut"] if shortcut else [])


def verify_panel(version, interpreter, shortcut):
    folder = CACHE / version
    conf = info(folder / ".mcp.json")["mcpServers"]["pinned-messages"]
    require(conf["command"] == interpreter and conf["args"] == server_args(shortcut) and conf["cwd"] == ".",
            "Unexpected plugin launch command.")
    def request(method, params):
        payload = json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params))
        raw = run(conf["command"], *conf["args"], cwd=folder, stdin=payload+"\n")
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
        if WINDOWS:
            require("Ctrl+V" in page and "⌘" not in page, "Panel platform mismatch.")
    print("Both MCP panels and pin tools verified.")
    if WINDOWS:
        result = request("tools/call", {"name": "pins_version", "arguments": {"verify": True}})
        status = result["_meta"]["pins"]["status"]
        require(status in ("ok", "account"), "The server could not reach the local Desktop engine.")
        if status == "account":
            print("Sign in to Desktop and check workspace support before pinning.")
        print("Local engine reached. Check both views in Desktop with a sample chat.")


def verify():
    record, registered, plugin = inspect_install()
    require(record and registered and plugin and plugin["enabled"], "Plugin missing or disabled. Repair with the installed release or a newer one.")
    version = record["version"]
    require(plugin["version"] == version and (not SERVICE or SERVICE.exists()) and (CACHE / version).is_dir(), "Plugin or shortcut missing. Repair with the installed release or a newer one.")
    interpreter = record["python"] if WINDOWS else PYTHON
    require(Path(interpreter).is_absolute() and Path(interpreter).is_file(),
            "The installed Python runtime is missing. Run install with a persistent native Python to repair.")
    verify_panel(version, interpreter, record.get("shortcut", False))
    if WINDOWS:
        if record.get("shortcut"):
            try:
                status = windows_runtime.check_shortcut(CACHE / version)
                print("Ctrl+Shift+K helper compiled.", status)
            except OSError:
                print("Warning: Windows shortcut check failed. Check Windows PowerShell and .NET Framework. "
                      "Use Add pin until the shortcut check passes.")
        else:
            print("Windows shortcut disabled. Install with --shortcut to enable it.")
        print("GPT Pins", version, "is installed. Use Add pin or paste with Ctrl+V in Pinned Messages.")
        return
    run("/usr/bin/codesign", "--verify", "--strict", SERVICE)
    status = run(SERVICE / EXECUTABLE, "--check")
    require(status in ("ok","account"), "Service could not reach the local Codex engine.")
    print("Shortcut signature and local engine verified.")
    if status == "account":
        print("Sign in to ChatGPT Desktop before using pins.")
    print("GPT Pins", version, "is installed. Use ⇧⌘K on selected Codex text.")


def register(bundle):
    # Never refresh the real user's Services registry from an isolated test home.
    import pwd
    if HOME == Path(pwd.getpwuid(os.getuid()).pw_dir).resolve():
        run(bundle / EXECUTABLE, "--register")
    else:
        print("Isolated home. Skipped macOS Services registration.")


def build(folder, version, repo, shortcut=False):
    target = folder / "new"
    source = target / "marketplace"
    payload = fingerprint(ASSETS)
    shutil.copytree(ASSETS / "marketplace", source, ignore=shutil.ignore_patterns(".DS_Store","__pycache__"))
    bundle = None
    if WINDOWS:
        config = source / PLUGIN / ".mcp.json"
        manifest = info(config)
        manifest["mcpServers"]["pinned-messages"].update(command=PYTHON, args=server_args(shortcut))
        config.write_text(json.dumps(manifest, indent=2)+"\n", encoding="utf-8")
    else:
        print("Building the shortcut locally. The first build can take a minute.", flush=True)
        run("/bin/sh", ASSETS / "macOS/build.sh", folder, timeout=300)
        bundle = folder / SERVICE.name
        plist = plistlib.loads((bundle / "Contents/Info.plist").read_bytes())
        require(plist["CFBundleShortVersionString"] == version and plist["GPTPinsCodexHome"] == str(CODEX)
                and plist["NSServices"][0]["NSKeyEquivalent"]["default"] == "K",
                "Incompatible shortcut metadata.")
    record = dict(id=ID, version=version, source=fingerprint(source), plugin=fingerprint(source / PLUGIN),
                  service=fingerprint(bundle) if bundle else None, repo=repo, payload=payload,
                  platform="windows" if WINDOWS else "macOS", python=PYTHON, shortcut=shortcut)
    (target / "receipt.json").write_text(json.dumps(record)+"\n")
    return target, bundle


def change(action, before, version, repo, shortcut=False):
    record, registered, plugin = before
    uninstall = action == "uninstall"
    temp = Path(tempfile.mkdtemp(prefix=".gpt-pins-", dir=CODEX))
    backup = temp / "previous"
    old_service = temp / "previous.service"
    cleanup = True
    try:
        if not uninstall:
            target, bundle = build(temp, version, repo, shortcut)
            if SERVICE:
                SERVICE.parent.mkdir(parents=True, exist_ok=True)
        require(inspect_install() == before, "Setup changed during preparation. Retry.")
        require(not SERVICE or (uninstall and not SERVICE.exists()) or SERVICE.parent.stat().st_dev == temp.stat().st_dev,
                "Codex and Services must be on the same volume.")
        if record:
            shutil.copytree(ROOT, backup)
        if SERVICE and SERVICE.exists():
            shutil.copytree(SERVICE, old_service)
        try:
            if plugin:
                cli("remove", ID)
            if uninstall and registered:
                cli("marketplace", "remove", "gpt-pins")
            if record:
                ROOT.rename(temp / "retired")
            if SERVICE and SERVICE.exists():
                SERVICE.rename(temp / "retired.service")
            if uninstall:
                require(inventory() == (False, None), "Uninstall incomplete.")
                if old_service.exists():
                    register(old_service)
                print("Removed GPT Pins integration. Saved pins and the management skill were kept.")
            else:
                target.rename(ROOT)
                if bundle:
                    bundle.rename(SERVICE)
                if not registered:
                    cli("marketplace", "add", MARKET)
                cli("add", ID)
                verify()
                if SERVICE:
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
            if SERVICE and SERVICE.exists():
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
    shortcut = args.shortcut if args.shortcut is not None else (record or {}).get("shortcut", False)
    repo = args.repo or (record or {}).get("repo")
    if repo:
        require(re.fullmatch("[A-Za-z0-9][A-Za-z0-9-]{0,38}/gpt-pins", repo), "Use OWNER/gpt-pins for --repo.")
    if record:
        require(not record.get("repo") or repo == record["repo"], "Release repository changed. Check the source.")
        require(number >= version_number(record["version"]), "This skill is older than the installed plugin.")
        if version == record["version"]:
            require(fingerprint(ASSETS) == record["payload"],
                    "This release was modified without changing its version.")
            if (registered and plugin and plugin["enabled"] and (not SERVICE or SERVICE.exists())
                    and record.get("python", PYTHON) == PYTHON
                    and record.get("shortcut", False) == shortcut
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
    change(args.action, before, version, repo, shortcut)


@contextlib.contextmanager
def installation_lock():
    if WINDOWS:
        import msvcrt
        lock = CODEX / ".gpt-pins.lock"
        require(not linked(lock), "Unsafe installer lock path.")
        with lock.open("a+b") as handle:
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                raise Problem("Another GPT Pins operation is in progress.") from None
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        handle = os.open(CODEX, os.O_RDONLY)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(handle)


def main():
    global desktop
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["install","diagnose","update","uninstall"])
    parser.add_argument("--repo", help="Remember the user-provided GitHub OWNER/gpt-pins for future updates")
    parser.add_argument("--shortcut", action=argparse.BooleanOptionalAction, default=None,
                        help="Enable or disable Ctrl+Shift+K in Windows Desktop")
    args = parser.parse_args()
    if args.shortcut is not None and (not WINDOWS or args.action not in ("install", "update")):
        parser.error("Use --shortcut or --no-shortcut only for Windows install or update.")
    if WINDOWS:
        for stream in (sys.stdout, sys.stderr):
            stream.reconfigure(encoding="utf-8")
    else:
        os.umask(0o077)
    desktop = preflight(args.action)
    require(CODEX.is_dir(), "Open ChatGPT Desktop and set up Codex first.")
    with installation_lock():
        manage(args)


if __name__ == "__main__":
    try:
        main()
    except PermissionError as error:
        sys.exit(f"GPT Pins stopped. Check permissions and close any open Pinned Messages panels. {error}")
    except (Problem, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
        sys.exit(f"GPT Pins stopped. {error}")
