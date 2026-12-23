# AI Account Switcher

Switch between multiple Claude Code and Codex CLI accounts from your macOS menu bar, with live usage for every account.

This is a fork of [Symbioose/claude-account-switcher](https://github.com/Symbioose/claude-account-switcher) (MIT). It fixes usage being wrong or missing when you have more than two accounts, and adds a few options. Credit for the original app goes to its author.

![Screenshot](screenshot.png)

## What this fork changes

- **Correct usage per account.** The live Claude Code login can change outside the app (`/login`, `claude auth login`). The app now identifies the live account from its Keychain token (`accountUuid`) on every refresh instead of trusting its own "active" flag. Before, it showed the live account's usage under another account's name.
- **No more overwritten logins.** Switching used to save the live tokens into the account the config believed was active, which could overwrite another account's saved login. The live tokens now go to their real owner, logged-out (blank) tokens are never saved, and switching to a saved login that belongs to another account is refused.
- **Saved accounts stay fresh.** Claude access tokens last a few hours. Saved, non-active accounts are now refreshed with their refresh token (the live login is never touched, since Claude Code manages it).
- **Clear status labels:** `Login required`, `Rate limited`, `Offline`, or "Saved login is another account's" instead of one generic "unavailable".
- **Short account labels.** Each row shows the company name and logo (or "Personal" with a person icon) instead of the full email; hover a row to see the email, plan and org. Labels come from each account's own data (email domain, plan, org name), so nothing is configured per user. Logos are fetched from the company's own website and cached for a week; only if that site has no usable icon is the domain (never the email) sent to Google's favicon service.
- **5h usage in the menu bar** next to the icon, a refresh button on the section header, and a Settings menu (auto-switch, auto-start 5h window, notifications on/off; problem alerts always show).
- **Polite polling.** Anthropic's usage endpoint rate-limits each account strictly (a 429 can mean an hour's wait). The active account refreshes every 2 minutes, saved accounts every 10, `Retry-After` is always honoured, and the last real numbers stay on screen marked "as of HH:MM".
- **Optional: auto-start the 5-hour window.** Claude's 5-hour window starts at your first message. When enabled, the app sends a 1-token message (`hi`, Claude Haiku) from an account whose window is idle, so the next window starts and resets sooner. This sends a real message through your subscription login and counts a tiny amount of usage. It is **off by default**, and runs at most once per account every 15 minutes.

Saved accounts, Keychain entries (`claude-switcher:*`, `codex-switcher:*`) and the config path are the same as upstream, so an existing install keeps its accounts.

## Install

1. Download `AI-Account-Switcher-vX.Y.Z.zip` from the [latest release](https://github.com/pushkarsingh32/claude-account-switcher/releases/latest) (Apple Silicon Macs).
2. Unzip it and drag **AI Account Switcher.app** to `/Applications`.
3. Launch it; it appears in the menu bar. The app is ad-hoc signed, not notarized, so on first launch macOS may block it: open **System Settings -> Privacy & Security** and click **Open Anyway** (or run `xattr -dr com.apple.quarantine "/Applications/AI Account Switcher.app"`).

Or build from source (below).

It can be installed next to the original "Claude Switcher" (different bundle id), but run only one of them at a time: both write the same config and Keychain entries.

## Usage

Open the menu bar icon to:

- click any Claude or Codex account to make it active
- add a Claude account with `claude auth login`
- add a Codex account with a visible Terminal-based `codex login` flow
- refresh live usage manually
- enable or disable auto-switch separately for Claude and Codex
- remove saved inactive accounts from Keychain

After switching Claude, verify from any terminal:

```bash
claude auth status
```

After switching Codex, verify with:

```bash
codex login status
```

## How it works

Claude Code stores OAuth credentials in macOS Keychain under `Claude Code-credentials` and account metadata in `~/.claude.json`. The app backs up each saved Claude account under `claude-switcher:{email}`, then restores the selected backup into Claude Code's active credential slot and updates `~/.claude.json`.

Codex CLI stores ChatGPT authentication in `~/.codex/auth.json` when `cli_auth_credentials_store = "file"` is used. The app backs up each saved Codex session under `codex-switcher:{email}` and restores the selected session back to `~/.codex/auth.json` with `0600` permissions.

Auto-switch is disabled by default. When enabled, usage refreshes in the background and the app switches only within the same provider. A full Claude account switches to another Claude account; a full Codex account switches to another Codex account.

### Architecture

```text
macOS Keychain
├── Claude Code-credentials       active Claude token
├── claude-switcher:user1@...     saved Claude account
├── claude-switcher:user2@...     saved Claude account
├── codex-switcher:user1@...      saved Codex auth.json
└── codex-switcher:user2@...      saved Codex auth.json

~/.claude.json
└── oauthAccount                  swapped on Claude account switch

~/.codex/auth.json
└── tokens                        swapped on Codex account switch

~/.config/claude-switcher/accounts.json
└── provider, email, plan, active state, settings
```

## Codex setup note

Codex keyring storage is detected but not switched in this release. When adding a Codex account, the app opens Terminal and runs Codex login with file-mode credentials. You can also configure file mode explicitly:

```toml
# ~/.codex/config.toml
cli_auth_credentials_store = "file"
```

Then run:

```bash
codex login
```

If a saved Codex session expires because its refresh token was already rotated, the app refuses to restore that stale session and shows **Login required** for usage. Add that Codex account again to refresh the saved Keychain backup.

## Security

- Saved account backups are stored in macOS Keychain
- The app config stores metadata only and is written with `0600` permissions
- The config directory is written with `0700` permissions
- Email validation prevents Keychain service-name injection
- Subprocess calls do not use `shell=True`
- Network usage checks run with short timeouts in background workers
- Keychain reads/writes use short timeouts so the menu bar UI does not hang indefinitely

## Requirements

- macOS 12 or later
- Claude Code CLI for Claude account switching
- Codex CLI for Codex account switching
- Codex file-mode credentials for Codex switching in this version

## Build from source

```bash
git clone https://github.com/pushkarsingh32/claude-account-switcher.git
cd claude-account-switcher
# py2app needs a Python whose zlib is a separate module (python.org or Homebrew).
# uv's standalone Pythons build zlib in and py2app fails on them.
/opt/homebrew/bin/python3.13 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

Run directly:

```bash
ai-account-switcher
```

Build the standalone app:

```bash
bash build_app.sh
# Output: dist/AI Account Switcher.app
```

Run tests:

```bash
pytest tests/ -q
```

## License

MIT
