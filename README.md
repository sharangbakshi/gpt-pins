# gpt-pins

Save a prompt or reply from a local Codex chat and find it later in **Pinned Messages**. Browse pins for one chat or across projects, search the full text, and open the original message with its surrounding conversation.

This independent macOS project includes a Codex management skill, an MCP plugin with two panels, and a native selection shortcut. The skill folder contains all three.

![A selected prompt highlighted with the nearby reply in a sample chat](docs/context.png)

*Sample conversation in the plugin panel. [See the narrow dark sidebar](docs/pins-dark.png).*

## Before installing

- Use an Apple silicon Mac running macOS 14 or later. Open ChatGPT Desktop with Codex enabled and sign in. The installer checks Applications and your user Applications folder for the bundled Codex CLI.
- Install Apple's Command Line Tools or Xcode with Swift and Python 3.9 or newer. If the tools are missing, Codex can help open the Apple installer. You may need to approve that dialog and run setup again.
- The CLI needs local plugin marketplaces, MCP Apps and local chat history support. Desktop builds can differ. The installer checks for conflicts with an existing Pinned Messages setup and leaves unmanaged copies alone.

## Install from GitHub

This repository is private. Accept your GitHub invitation first and make sure Git on your Mac can access the repository. Review the source, then send this in a Codex chat.

```text
$skill-installer install https://github.com/sharangbakshi/gpt-pins/tree/main/skills/gpt-pins
```

On the next turn, send the following.

```text
$gpt-pins install
```

Approve the requested local changes. The first build can take a minute. Reopen **Pinned Messages** in the sidebar. If the app still shows the previous state, restart Desktop after any active tasks finish.

### From a local copy

Open the extracted repository folder in Codex and ask it to use [the local skill](skills/gpt-pins/SKILL.md) to install GPT Pins. For a persistent skill, copy the entire `skills/gpt-pins` folder into your Codex skills directory without overwriting an existing copy. The default destination is `~/.codex/skills/gpt-pins`. Alternatively, from the repository root run the manager directly.

```sh
/usr/bin/python3 -I -B skills/gpt-pins/scripts/manage.py install
```

## Try it

1. Select a distinctive phrase in a saved prompt or reply. Press **⇧⌘K** or choose **ChatGPT → Services → Pin Codex Message**. Review the match and click **Pin Message**. The shortcut searches recent local chats and asks you to choose when the text repeats.
2. Open **Pinned Messages**. Visible panels check for pin changes every 3.5 seconds and on focus. **Add pin** lets you browse recent or archived chats. You can also drop or paste text into the panel.
3. Use **Pinned (n)** within a chat or **All pins** for the library. If Desktop omits a chat ID, use **Choose chat**. Filters include sender, project and conversation.
4. **View in context** highlights the original by ID with up to three nearby messages on each side. **Open chat** opens the native conversation at chat level. **Unpin** removes the saved copy after confirmation.

## Manage the integration

| Codex request | What happens |
| --- | --- |
| `$gpt-pins install` | Install the bundled release or repair missing components of that release. |
| `$gpt-pins diagnose` | Check the managed files, CLI registration, MCP panels, signed shortcut and local engine. |
| `$gpt-pins update` | Use a newer local copy or stage the trusted GitHub release and apply it after review. |
| `$gpt-pins uninstall` | Remove the managed plugin, marketplace and service. Keep the skill and pins. |

The [manager](skills/gpt-pins/scripts/manage.py) operates on the version bundled alongside it. The skill handles staging a newer release for an online update. Supply the repository URL if Codex has no saved source. The updater rejects downgrades and attempts to restore the previous integration if verification fails. The management skill remains in place. If you need to repair a newer installation, use the same or a newer release.

## Files and privacy

- The manager uses the Codex CLI to register `pinned-messages@gpt-pins`. It stores the local source and receipt in `$CODEX_HOME/gpt-pins` and builds an ad hoc signed service at `~/Library/Services/Pin Codex Message.service`. Swift can leave a cache in `~/Library/Caches/gpt-pins`. The default Codex home is `~/.codex`.
- The service receives selected text on demand. The plugin uses the local Codex engine for account-scoped history and stores snapshots of message text, identifiers, titles and timestamps in `$CODEX_HOME/pinned-messages`. It excludes attachments, tool output and intermediate progress. The plugin does not send text to a model or synchronize pins across devices.
- SQLite files are owner-only, without separate database encryption. Copies survive source deletion and uninstallation. Unpin sensitive material before uninstalling. The manager does not erase the pin store.
- The desktop shortcut depends on macOS exposing selected text and the key combination being available. The diagnostic check does not simulate a key press. If necessary, check **System Settings → Keyboard → Keyboard Shortcuts → Services**.

## Verification for maintainers

Run from the repository root on a compatible Mac with the built-in Codex Skill Installer available.

```sh
/usr/bin/python3 -B tests/test_pins.py
python3 -B tests/lifecycle.py
```

The lifecycle test feeds a local ZIP into the installed Codex Skill Installer and uses a temporary home. It runs the actual plugin CLI, compiles and signs the service, checks both panels, simulates a failed and successful upgrade and checks that a sample database and unrelated configuration survive. It skips macOS Services registration. No GitHub account or live chat is needed.

For a release, also check the GitHub installation path on another Mac, test ⇧⌘K on a sample message, confirm automatic refresh and open its context in both panels.
