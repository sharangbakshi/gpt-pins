# gpt-pins

Save a prompt or reply from a local Codex chat and find it later in **Pinned Messages**. Browse pins for one chat or across projects, search the full text, and open the original message with its surrounding conversation.

The same Codex skill installs the two-panel MCP plugin on Mac and Windows. Both platforms support a native selection shortcut. On Windows it is optional.

> **Windows preview · 0.7.0** — The installer and panels were tested in simulation on macOS. The shortcut compiled against .NET Framework 4.8 reference assemblies and its request code was exercised against a local test profile. Windows Desktop, the actual keypress and the dialog still need a native test. For this preview use the [local copy instructions](#from-a-local-copy).

![A selected prompt highlighted with the nearby reply in a sample chat](docs/context.png)

*Sample conversation in the plugin panel. [See the narrow dark sidebar](docs/pins-dark.png).*

## Before installing

Open ChatGPT Desktop with Codex enabled and sign in. The bundled CLI needs local plugin marketplaces, MCP Apps and local chat history. Use a standard user account.

| Platform | Requirements | Pin a message |
| --- | --- | --- |
| Mac | Apple silicon, macOS 14+, Apple Command Line Tools or Xcode with Swift and Python 3.9+. Install Desktop in Applications or your user Applications folder. | Select text in ChatGPT and press **⇧⌘K**, or paste in the panel with **⌘V**. |
| Windows preview | Native Windows 11, current ChatGPT Desktop with the OpenAI.Codex package, Windows PowerShell 5.1, .NET Framework 4.8 and a persistent 64-bit Python 3.9+ with SQLite. Start with x64. ARM64 remains unverified. | Select text in Desktop and press **Ctrl+Shift+K** if enabled. Or use **Add pin**, drop text or paste with **Ctrl+V** in the panel. |

Use the Windows-native Codex agent for this setup. A WSL session can use a different home directory and chat history. Use the same Windows profile and Codex home as Desktop. The installer leaves unmanaged installations alone.

## Install from GitHub

This downloads the version on GitHub's main branch. Review the source, then send this in a Codex chat.

```text
$skill-installer install https://github.com/sharangbakshi/gpt-pins/tree/main/skills/gpt-pins
```

On the next turn, send the following.

```text
$gpt-pins install
```

On Windows, opt in when asked about **Ctrl+Shift+K**, or include “with the Windows shortcut” in your install request. Approve the requested local changes. The first Mac build can take a minute. Reopen **Pinned Messages** in the sidebar. If the app still shows the previous state, restart Desktop after any active tasks finish.

### From a local copy

Open the extracted repository folder in Codex and ask it to use [the local skill](skills/gpt-pins/SKILL.md) to install GPT Pins. For a persistent skill, copy the entire `skills/gpt-pins` folder into your Codex skills directory without overwriting an existing copy. The default destination is `~/.codex/skills/gpt-pins`. Then send `$gpt-pins install` in Codex. For direct installation, run one of these commands from the extracted repository root.

**Windows PowerShell · test the full preview**

```powershell
py -3 -I -B -X utf8 .\skills\gpt-pins\scripts\manage.py install --shortcut
```

Run this from the extracted folder that contains this README. If the Python launcher is unavailable, use a verified native `python.exe` instead of `py -3`. Omit `--shortcut` for a first install with just the panels. Run the same command with `--no-shortcut` to turn the shortcut off. Updates and repairs preserve the choice unless you specify a change. After changing the setting, restart Desktop when active tasks finish and open Pinned Messages.

**macOS**

```sh
/usr/bin/python3 -I -B skills/gpt-pins/scripts/manage.py install
```

## Try it

1. Open **Pinned Messages → Add pin**, choose a saved chat and click **Pin**. You can also paste a distinctive phrase into **Find message** and confirm the correct result. On Mac you can select a phrase directly in Desktop, press **⇧⌘K** and confirm **Pin Message**.
2. Open **Pinned Messages**. Visible panels check for pin changes every 3.5 seconds and on focus. **Add pin** lets you browse recent or archived chats. You can also drop or paste text into the panel.
3. Use **Pinned (n)** within a chat or **All pins** for the library. If Desktop omits a chat ID, use **Choose chat**. Filters include sender, project and conversation.
4. **View in context** highlights the original by ID with up to three nearby messages on each side. **Open chat** opens the native conversation at chat level. **Unpin** removes the saved copy after confirmation.

### Windows shortcut

1. Open Pinned Messages once so Desktop starts the plugin. Return to a saved Codex chat. Select a distinctive phrase of 6 to 8,192 characters and press **Ctrl+Shift+K**.
2. If Desktop exposes the selection, the helper searches automatically. If the dialog shows an empty box, copy a phrase and paste it with **Ctrl+V**, then choose **Find message**. You can also browse with **Add pin** in the sidebar.
3. Check the sender, chat, timestamp and excerpt. Use the dropdown to distinguish repeated phrases. **Pin message** saves the full original. **Cancel** leaves the library unchanged.

The helper runs in Windows PowerShell while the enabled plugin is running. It registers the hotkey only while the OpenAI.Codex package is in the foreground. It checks the window again before requesting a selection through Windows UI Automation. It does not monitor keystrokes, read the clipboard in the background, or create a login item. The source is bundled as [Shortcut.cs](skills/gpt-pins/assets/marketplace/plugins/pinned-messages/Shortcut.cs). Windows compiles it locally. A policy that prevents compilation can leave the shortcut unavailable while the panels still work.

If the shortcut seems inactive, open Pinned Messages, switch back to a chat, and try again. Run the following from the same extracted folder to check the helper. A reported conflict means another program may own the shortcut. Close the conflicting binding or use **Add pin**. An inactive helper just after setup can mean Desktop has yet to start the plugin.

```powershell
py -3 -I -B -X utf8 .\skills\gpt-pins\scripts\manage.py diagnose
```

## Manage the integration

| Codex request | What happens |
| --- | --- |
| `$gpt-pins install` | Install the bundled release or repair missing components of that release. |
| `$gpt-pins diagnose` | Check the managed files, CLI registration, MCP panels, local engine, Mac service signature or Windows helper status. |
| `$gpt-pins update` | Use a newer local copy or stage the trusted GitHub release and apply it after review. |
| `$gpt-pins uninstall` | Remove the managed plugin, marketplace and any installed shortcut. Keep the skill and pins. |

The [manager](skills/gpt-pins/scripts/manage.py) operates on the version bundled alongside it. The skill handles staging a newer release for an online update. Supply the repository URL if Codex has no saved source. The updater rejects downgrades and attempts to restore the previous integration if verification fails. The management skill remains in place. If you need to repair a newer installation, use the same or a newer release.

## Files and privacy

- The manager uses the Codex CLI to register `pinned-messages@gpt-pins`. It stores the local source and receipt in `$CODEX_HOME/gpt-pins`. On Mac it builds an ad hoc signed service at `~/Library/Services/Pin Codex Message.service`. Swift can leave a cache in `~/Library/Caches/gpt-pins`. The default Codex home is `~/.codex`.
- On Windows, the installer discovers the Desktop CLI from the current user's package registration. It records the Python executable path in the managed local copy. Run install again to repair after replacing Python. A small installer lock file may remain in the Codex home. Removing the plugin also stops the shortcut helper.
- The Mac service receives selected text on demand. The plugin uses the local Codex engine for account-scoped history and stores snapshots of message text, identifiers, titles and timestamps in `$CODEX_HOME/pinned-messages`. It excludes attachments, tool output and intermediate progress. The plugin does not send text to a model or synchronize pins across devices.
- SQLite files are owner-only, without separate database encryption. Copies survive source deletion and uninstallation. Unpin sensitive material before uninstalling. The manager does not erase the pin store.
- Windows checks the folder and database access rules before each open. If storage is rejected, check that the Codex home is local and private. The installer does not relax existing permissions or change PowerShell policy.
- The Mac shortcut depends on macOS exposing selected text and the key combination being available. The diagnostic check does not simulate a key press. If necessary, check **System Settings → Keyboard → Keyboard Shortcuts → Services**.

## Verification for maintainers

Run from the repository root with a native Python 3 interpreter. On Windows replace `python3` with `py -3`. The lifecycle test requires the built-in Codex Skill Installer and a compatible local Desktop installation.

```sh
python3 -B -m unittest discover -s tests
python3 -B tests/lifecycle.py
```

The lifecycle test feeds a local ZIP into the Skill Installer and sets a disposable Codex home. It runs the plugin CLI, verifies both panel resources, checks repair and rollback, and tests preservation of a sample database and unrelated configuration. On Mac it builds and signs the service and skips live Services registration. The Windows branch uses the native package when run on Windows.

### Windows preview acceptance check

1. Test the extracted build in a Windows 11 test profile, including a path with spaces and accented characters. Run `diagnose` after installation and reopen Desktop.
2. Open the library and a chat panel. Pin both a prompt and a reply from a saved chat. Verify **Ctrl+V**, **Add pin**, search, the correct source for duplicate text, **View in context** and **Open chat**. If search is unavailable, try **Choose chat**.
3. Confirm pin and unpin changes appear in another visible panel without manual refresh. Check saved copies after restart and isolation after a workspace switch.
4. With the shortcut enabled, try **Ctrl+Shift+K** on a saved reply. Record whether the text was detected automatically or needed a manual paste. Cancel once and confirm no pin was created. Then confirm a duplicate phrase in the correct chat and verify the full message appears in both panels. Retry the shortcut on the same message and check that it is marked **Already pinned**.
5. Switch to another application and check that the shortcut does not open GPT Pins there. Test again after a Desktop restart, then disable it with `install --no-shortcut` and confirm both panels still work.
6. Verify update and uninstall with sample data. Close the panels before retrying if Windows reports locked files. Confirm existing pins survive reinstall. Record the Windows version, architecture and Desktop version with the result.


To remove the test integration from the extracted folder, run the command below. Reopen Desktop after active work finishes. Saved pins stay on the PC.

```powershell
py -3 -I -B -X utf8 .\skills\gpt-pins\scripts\manage.py uninstall
```
