# AI Account Switcher: multiple Claude Code and Codex accounts on one Mac

[![Latest release](https://img.shields.io/github/v/release/pushkarsingh32/ai-account-switcher?style=flat-square)](https://github.com/pushkarsingh32/ai-account-switcher/releases/latest)
[![Downloads](https://img.shields.io/github/downloads/pushkarsingh32/ai-account-switcher/total?style=flat-square)](https://github.com/pushkarsingh32/ai-account-switcher/releases)
[![macOS 12+](https://img.shields.io/badge/macOS-12%2B-000?style=flat-square&logo=apple)](#install)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue?style=flat-square)](#license)

A free, open-source macOS menu bar app to **switch between multiple Claude Code accounts** (and Codex CLI accounts) in one click, and see the **5-hour and weekly usage limits of every account** at a glance. When one Claude Pro, Max or Team account hits its limit, switch to the next (or let it auto-switch) without logging out or opening a browser.

This is a fork of [Symbioose/claude-account-switcher](https://github.com/Symbioose/claude-account-switcher) (MIT). It fixes usage being wrong or missing when you have more than two accounts, and adds a few options. Credit for the original app goes to its author.

![Screenshot](screenshot.png)

## What this fork changes

- **Correct usage per account.** The live Claude Code login can change outside the app (`/login`, `claude auth login`). The app now identifies the live account from its Keychain token (`accountUuid`) on every refresh instead of trusting its own "active" flag. Before, it showed the live account's usage under another account's name.
- **No more overwritten logins.** Switching used to save the live tokens into the account the config believed was active, which could overwrite another account's saved login. The live tokens now go to their real owner, logged-out (blank) tokens are never saved, and switching to a saved login that belongs to another account is refused.
- **Saved accounts stay fresh.** Claude access tokens last a few hours. Saved, non-active accounts are now refreshed with their refresh token (the live login is never touched, since Claude Code manages it).
- **Clear status labels:** `Login required`, `Rate limited, retry in 34m`, `Offline` or "Wrong saved login" on the card, instead of one generic "unavailable".
- **Account cards.** Each account is a card with its logo, name, plan, a bar for the 5-hour and the weekly window, and the time until each resets. Hover a card to see the email, plan, org and exact reset times. Names come from each account's own data (email domain, plan, org name), so nothing is configured per user. Logos are fetched from the company's own website and cached for a week; only if that site has no usable icon is the domain (never the email) sent to Google's favicon service.
- **Near-limit suggestion.** When the active account passes 85%, the menu offers a one-click switch to the account with the most room.
- **Nothing jumps.** Switching updates the cards in place: rows keep their order and size, and the menu bar item keeps room for your longest account name.
- **Usage in the menu bar** next to the icon, a refresh button on the section header, and a Settings menu.
- **Polite polling.** Anthropic's usage endpoint rate-limits each account strictly (a 429 can mean an hour's wait). The active account refreshes every 5 minutes by default (2 to 5, your choice), saved accounts every 10, `Retry-After` is always honoured, and the last real numbers stay on screen marked `~` with their age.
- **Optional: auto-start the 5-hour window.** Claude's 5-hour window starts at your first message. When enabled, the app sends a 1-token message (`hi`, Claude Haiku) from an account whose window is idle, so the next window starts and resets sooner. This sends a real message through your subscription login and counts a tiny amount of usage. It is **off by default**, and runs at most once per account every 15 minutes.

Saved accounts, Keychain entries (`claude-switcher:*`, `codex-switcher:*`) and the config path are the same as upstream, so an existing install keeps its accounts.

## Install

1. Download `AI-Account-Switcher-vX.Y.Z.zip` from the [latest release](https://github.com/pushkarsingh32/ai-account-switcher/releases/latest) (Apple Silicon Macs).
2. Unzip it and drag **AI Account Switcher.app** to `/Applications`.
3. Launch it; it appears in the menu bar. The app is ad-hoc signed, not notarized, so on first launch macOS may block it: open **System Settings -> Privacy & Security** and click **Open Anyway** (or run `xattr -dr com.apple.quarantine "/Applications/AI Account Switcher.app"`).

Or build from source (below).

It can be installed next to the original "Claude Switcher" (different bundle id), but run only one of them at a time: both write the same config and Keychain entries.

## Usage

Open the menu bar icon to:

- click a Claude or Codex card to make it active, or press **⌘1** to **⌘9**, or use the arrow keys and Return
- **Add Account -> Claude Code** runs `claude auth login`; **Add Account -> Codex CLI** opens a Terminal with `codex login`
- refresh usage with the button at the right of the section header (opening the menu also refreshes numbers older than a minute)
- **Settings**: menu bar style, usage shown as used or remaining percent, refresh every 2, 3, 4 or 5 minutes, or a random 2-5 minutes each time (default 5), auto-switch at limit (per provider), auto-start an idle 5-hour window, notifications on/off (problem alerts always show), profile photos from Gravatar (off by default; only a SHA-256 hash of the email is sent)
- **Settings -> Menu bar**: Minimal (`49%`), Compact (`Acme · 5h 49% · 7d 20%`), Full (whole company name) or Custom (pick the parts), optionally with the account's logo instead of the app icon, and a short name per account; `~49%` marks last known numbers
- **Personal accounts** get a letter avatar, company accounts their logo
- **Polite to Anthropic's usage limit**: each account is asked at most once a minute, however often you open the menu or press refresh, and Anthropic's Retry-After is kept across restarts
- **Works behind corporate proxies** (Zscaler and similar): HTTPS is verified with the macOS Keychain
- **Settings -> Remove Account** deletes a saved, inactive account from the Keychain, after asking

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
git clone https://github.com/pushkarsingh32/ai-account-switcher.git
cd ai-account-switcher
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

## FAQ

**How do I use two (or more) Claude Code accounts on one Mac?**
Add each account once with **Add Account -> Claude Code**. The app keeps a copy of each login in the macOS Keychain and swaps the active Claude Code login when you click an account. Run `claude auth status` to confirm which one is active.

**How do I see how much of my Claude 5-hour limit is left?**
Every account row shows its 5-hour and 7-day usage with the time until reset, and the active account's 5-hour percentage sits next to the menu bar icon.

**Can it switch accounts automatically when I hit the limit?**
Yes. Turn on **Settings -> Auto-switch at limit**. When the active account reaches 100%, it switches to another saved account that still has room.

**Does it work with Claude Pro, Max and Team plans? With Codex?**
Yes, any account Claude Code can log in to, and ChatGPT accounts used by the Codex CLI.

**Is it safe?**
Logins stay in your macOS Keychain; nothing is sent anywhere except Anthropic's and OpenAI's own endpoints (and, for company logos, the company's own website or Google's favicon service with the domain only). The code is MIT-licensed and readable in this repo.

**Does it run on Intel Macs?**
Not yet: release builds are for Apple Silicon. You can build from source on an Intel Mac.

## License

MIT
