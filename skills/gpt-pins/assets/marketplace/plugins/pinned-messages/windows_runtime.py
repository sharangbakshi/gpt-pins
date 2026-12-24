"""Native Windows helpers shared by the installer and the installed MCP server."""
import os
from pathlib import Path
import stat
import subprocess

# Use the current user's package registration. A Store update can move the CLI.
_PACKAGE = """
$package = Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1
if (!$package -or !$package.InstallLocation) { exit 2 }
[Console]::Write($package.InstallLocation)
"""

# Windows PowerShell 5.1 uses .NET Framework's ACL-aware CreateDirectory overload.
# Existing permissions are checked, never overwritten. Pass paths as data only.
_STORAGE = r"""
$root = $env:GPT_PINS_STORE
$me = [Security.Principal.WindowsIdentity]::GetCurrent().User
if (![IO.Directory]::Exists($root)) {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetAccessRuleProtection($true, $false)
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new(
        $me, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow'))
    [void][IO.Directory]::CreateDirectory($root, $acl)
}
$allowed = @($me.Value, 'S-1-5-18', 'S-1-5-32-544')
function Check-PrivatePath([string]$path, [bool]$directory) {
    if ([IO.File]::GetAttributes($path) -band [IO.FileAttributes]::ReparsePoint) { exit 3 }
    $acl = Get-Acl -LiteralPath $path
    if ($allowed -notcontains $acl.GetOwner([Security.Principal.SecurityIdentifier]).Value) { exit 3 }
    $private = $false
    foreach ($rule in $acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier])) {
        if ($rule.AccessControlType -ne 'Allow') { continue }
        if ($allowed -notcontains $rule.IdentityReference.Value) { exit 3 }
        if ($rule.IdentityReference.Value -eq $me.Value -and
            (!$directory -or ($rule.InheritanceFlags -band [Security.AccessControl.InheritanceFlags]::ObjectInherit))) {
            $private = $true
        }
    }
    if (!$private) { exit 3 }
}
Check-PrivatePath $root $true
foreach ($suffix in @('', '-journal', '-wal', '-shm')) {
    $file = $env:GPT_PINS_DATABASE + $suffix
    if ([IO.File]::Exists($file)) { Check-PrivatePath $file $false }
}
[Console]::Write('private')
"""


def powershell(script, timeout=15, **variables):
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    script = "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); " + script
    try:
        result = subprocess.run([shell, "-NoProfile", "-STA", "-NonInteractive", "-Command", script],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                env={**os.environ, **variables}, encoding="utf-8", check=True, timeout=timeout,
                                creationflags=subprocess.CREATE_NO_WINDOW)
    except (subprocess.SubprocessError, OSError, UnicodeError) as error:
        raise OSError("Windows PowerShell check failed.") from error
    return result.stdout.strip()


_cli = None


def desktop_cli():
    global _cli
    if _cli is None or not _cli.is_file():
        try:
            root = Path(powershell(_PACKAGE))
        except OSError:
            root = Path()
        candidate = root / "app/resources/codex.exe"
        if not root.is_absolute() or not candidate.is_file():
            raise FileNotFoundError("Could not locate ChatGPT Desktop's Codex CLI. Check the OpenAI.Codex "
                                    "package and PowerShell access in the current Windows account.")
        _cli = candidate
    return _cli


def is_link(path):
    try:
        return bool(getattr(path.lstat(), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except FileNotFoundError:
        return False


def ensure_private(path):
    # Permissions can change without replacing a file. Check on each SQLite
    # open, leaving the background version-only polls free of subprocesses.
    root = path.parent
    paths = [root, path, *(Path(str(path) + s) for s in ("-journal", "-wal", "-shm"))]
    if any(is_link(p) for p in paths):
        raise PermissionError("Linked storage is unsupported.")
    if powershell(_STORAGE, GPT_PINS_STORE=str(root), GPT_PINS_DATABASE=str(path)) != "private":
        raise PermissionError("Private storage access could not be verified.")


# Windows PowerShell uses the in-box .NET Framework. The helper is compiled
# in memory. No startup entry, downloaded executable or keyboard hook.
_SHORTCUT = r"""
$framework = [Runtime.InteropServices.RuntimeEnvironment]::GetRuntimeDirectory()
$references = @('System.dll','System.Core.dll','System.Drawing.dll','System.Windows.Forms.dll',
    'System.Runtime.Serialization.dll','System.Xml.dll','WPF\WindowsBase.dll','WPF\UIAutomationClient.dll','WPF\UIAutomationTypes.dll') |
    ForEach-Object { Join-Path $framework $_ }
$source = [IO.File]::ReadAllText((Join-Path $env:GPT_PINS_PLUGIN 'Shortcut.cs'))
Add-Type -TypeDefinition $source -ReferencedAssemblies $references -Language CSharp
$family = (Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1).PackageFamilyName
if (!$family) { exit 2 }
if ($env:GPT_PINS_MODE -eq 'check') {
    [Console]::Write([PinsShortcut]::Status())
} else {
    [PinsShortcut]::Run($family, [int]$env:GPT_PINS_PARENT)
}
"""


def check_shortcut(folder):
    status = powershell(_SHORTCUT, GPT_PINS_PLUGIN=str(folder), GPT_PINS_MODE="check")
    if not status:
        raise OSError("Shortcut check unavailable.")
    return status


def shortcut_enabled(folder):
    import json
    try:
        config = json.loads((folder / ".mcp.json").read_text(encoding="utf-8"))
        return config["mcpServers"]["pinned-messages"]["args"][-1] == "--shortcut"
    except (OSError, ValueError, IndexError, KeyError, TypeError):
        return False


def run_shortcut(folder):
    # Multiple Codex sessions can launch this MCP. Elect just one per Windows
    # session. A waiting process takes over if that MCP shuts down.
    import ctypes
    from ctypes import wintypes
    import sys
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.ReleaseMutex.argtypes = kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    lock = kernel.CreateMutexW(None, False, r"Local\GptPinsShortcutLeader")
    if not lock:
        return
    try:
        while shortcut_enabled(folder):
            result = kernel.WaitForSingleObject(lock, 5000)
            if result == 258:  # WAIT_TIMEOUT
                continue
            if result not in (0, 128):  # WAIT_OBJECT_0 or WAIT_ABANDONED
                return
            try:
                if shortcut_enabled(folder):
                    # Run separately from the MCP transport. Never inherit its pipes.
                    powershell(_SHORTCUT, timeout=None, GPT_PINS_MODE="run", GPT_PINS_PLUGIN=str(folder),
                               GPT_PINS_PARENT=str(os.getpid()), GPT_PINS_PYTHON=sys.executable)
            except OSError:
                pass  # An optional helper failure must not disable either panel.
            finally:
                kernel.ReleaseMutex(lock)
            return
    finally:
        kernel.CloseHandle(lock)
