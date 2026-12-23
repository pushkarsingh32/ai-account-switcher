"""macOS menu bar application using rumps."""

import threading
import time
from pathlib import Path

import rumps
from AppKit import NSImage
from Foundation import NSOperationQueue, NSMakeSize

from claude_switcher import keychain, logos
from claude_switcher.account_display import account_rows
from claude_switcher.auto_switch import (
    account_key,
    choose_auto_switch_target,
    should_auto_switch,
)
from claude_switcher.codex_core import (
    check_codex_cli,
    import_current_codex_account,
    switch_codex_account,
    add_new_codex_account,
    remove_codex_account,
)
from claude_switcher.codex_usage import (
    fetch_active_codex_usage,
    fetch_codex_usage_for_account,
    codex_usage_state,
)
from claude_switcher.config import (
    load_accounts,
    get_active_account,
    load_settings,
    set_auto_start_window,
    set_auto_switch_enabled,
    DEFAULT_CONFIG_PATH,
)
from claude_switcher.core import (
    check_claude_cli,
    import_current_account,
    saved_login_belongs_to_account,
    switch_account,
    add_new_account,
    remove_saved_account,
)
from claude_switcher import claude_rows, warmup
from claude_switcher.usage_state import UsageState


PROVIDER_LABELS = {
    "claude": "Claude Code",
    "codex": "Codex CLI",
}
APP_NAME = "AI Account Switcher"
AUTO_SWITCH_COOLDOWN_SECONDS = 60
USAGE_REFRESH_SECONDS = claude_rows.LIVE_INTERVAL_SECONDS


def _on_main_thread(fn):
    """Schedule fn() to run on the main thread via Cocoa's operation queue."""
    NSOperationQueue.mainQueue().addOperationWithBlock_(fn)


class ClaudeSwitcherApp(rumps.App):
    def __init__(self):
        icon_path = Path(__file__).parent / "resources" / "icon.png"
        super().__init__("", icon=str(icon_path), template=True, quit_button=None)
        self.config_path = DEFAULT_CONFIG_PATH
        self._usage_cache: dict[tuple[str, str], str] = {}
        self._usage_state_cache: dict[tuple[str, str], UsageState] = {}
        self._usage_items: dict[tuple[str, str], rumps.MenuItem] = {}
        self._last_auto_switch_attempt: dict[str, float] = {}
        self._refresh_in_progress = False
        self._switch_in_progress: set[str] = set()
        self._last_hello: dict[str, float] = {}
        self._claude_poller = claude_rows.UsagePoller()
        self._logo_fetching: set[str] = set()
        self._first_launch()
        self._rebuild_menu()
        self._fetch_all_usage()
        self._auto_switch_timer = rumps.Timer(self._on_periodic_usage_refresh, USAGE_REFRESH_SECONDS)
        self._auto_switch_timer.start()

    def _first_launch(self):
        """Import existing Claude and Codex accounts on first launch."""
        if self.config_path.exists():
            return

        imported_any = False
        claude_available = check_claude_cli()
        codex_available = check_codex_cli()

        if claude_available:
            imported = import_current_account(self.config_path)
            if imported:
                imported_any = True
                rumps.notification(
                    title=APP_NAME,
                    subtitle="Claude account imported",
                    message=f"{imported.email} ({imported.subscription_type})",
                )

        if codex_available:
            try:
                imported = import_current_codex_account(self.config_path)
            except Exception as exc:
                imported = None
                rumps.notification(
                    title=APP_NAME,
                    subtitle="Codex import skipped",
                    message=str(exc),
                )
            if imported:
                imported_any = True
                rumps.notification(
                    title=APP_NAME,
                    subtitle="Codex account imported",
                    message=f"{imported.email} ({imported.subscription_type})",
                )

        if not imported_any and not claude_available and not codex_available:
            rumps.alert(
                title="CLI not found",
                message="Please install Claude Code or Codex CLI before using AI Account Switcher.",
            )

    def _rebuild_menu(self):
        """Rebuild the menu from current account state."""
        accounts = load_accounts(self.config_path)
        self.menu.clear()
        self._usage_items = {}

        claude_accounts = [a for a in accounts if a.provider == "claude"]
        codex_accounts = [a for a in accounts if a.provider == "codex"]

        if claude_accounts:
            self._add_provider_section("claude", claude_accounts)
        if codex_accounts:
            if claude_accounts:
                self.menu.add(rumps.separator)
            self._add_provider_section("codex", codex_accounts)

        self.menu.add(rumps.separator)
        self._add_auto_switch_menu()
        self.menu.add(rumps.MenuItem("\u271A  Add Claude account...", callback=self._on_add_claude_account))
        self.menu.add(rumps.MenuItem("\u271A  Add Codex account...", callback=self._on_add_codex_account))
        self.menu.add(rumps.MenuItem("\u21BB  Refresh usage", callback=self._on_refresh_usage))

        if accounts:
            remove_menu = rumps.MenuItem("\u2212  Remove account")
            for account in accounts:
                provider_label = "Claude" if account.provider == "claude" else "Codex"
                item = rumps.MenuItem(f"[{provider_label}] {account.email}", callback=self._on_remove_account)
                item._email = account.email
                item._provider = account.provider
                remove_menu.add(item)
            self.menu.add(remove_menu)

        self.menu.add(rumps.separator)
        self.menu.add(rumps.MenuItem("\u23FB  Quit", callback=rumps.quit_application))

    def _add_provider_section(self, provider: str, accounts):
        header = rumps.MenuItem(f"\u2500\u2500 {PROVIDER_LABELS[provider]} \u2500\u2500")
        header.set_callback(None)
        self.menu.add(header)

        rows = {row.email: row for row in account_rows(accounts)}
        for account in accounts:
            row = rows[account.email]
            has_creds = self._has_credentials(account)
            if has_creds:
                callback = (
                    self._on_claude_account_click
                    if provider == "claude"
                    else self._on_codex_account_click
                )
                item = rumps.MenuItem(row.label, callback=callback)
            else:
                item = rumps.MenuItem(f"{row.label}: unavailable", callback=None)
            item.state = 1 if account.active else 0
            item._menuitem.setToolTip_(row.tooltip)
            image = self._row_image(row)
            if image is not None:
                item._menuitem.setImage_(image)
            item._email = account.email
            item._provider = provider
            self.menu.add(item)

            if has_creds:
                key = account_key(account)
                cached = self._usage_cache.get(key, "\u2022\u2022\u2022")
                usage_label = rumps.MenuItem(f"       \u2502  {cached}", callback=None)
                usage_label._email = account.email
                usage_label._provider = provider
                self._usage_items[key] = usage_label
                self.menu.add(usage_label)

    def _row_image(self, row):
        """Company logo (cached), else a system symbol: person for personal, building for company."""
        path = logos.cached_logo(row.domain)
        image = NSImage.alloc().initWithContentsOfFile_(str(path)) if path else None
        if image is None:
            symbol = "person.crop.circle.fill" if row.kind == "personal" else "building.2.fill"
            description = "Personal account" if row.kind == "personal" else "Company account"
            image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(symbol, description)
            if image is not None:
                image.setTemplate_(True)
        if image is not None:
            image.setSize_(NSMakeSize(16, 16))
        if row.domain and logos.needs_fetch(row.domain) and row.domain not in self._logo_fetching:
            self._logo_fetching.add(row.domain)
            threading.Thread(target=self._fetch_logo, args=(row.domain,), daemon=True).start()
        return image

    def _fetch_logo(self, domain: str):
        try:
            found = logos.fetch_logo(domain)
        except Exception:
            found = None

        def _finish():
            self._logo_fetching.discard(domain)
            if found:
                self._rebuild_menu()

        _on_main_thread(_finish)

    def _add_auto_switch_menu(self):
        settings = load_settings(self.config_path)
        auto_menu = rumps.MenuItem("Auto-switch")
        for provider in ("claude", "codex"):
            item = rumps.MenuItem(PROVIDER_LABELS[provider], callback=self._on_toggle_auto_switch)
            item._provider = provider
            item.state = 1 if settings.auto_switch.get(provider, False) else 0
            auto_menu.add(item)
        self.menu.add(auto_menu)
        warm = rumps.MenuItem("Auto-start 5h window (Claude)", callback=self._on_toggle_auto_start_window)
        warm.state = 1 if settings.auto_start_window else 0
        self.menu.add(warm)

    def _has_credentials(self, account) -> bool:
        service = (
            f"claude-switcher:{account.email}"
            if account.provider == "claude"
            else f"codex-switcher:{account.email}"
        )
        return keychain.read_credentials(service) is not None

    def _can_auto_switch_to(self, account) -> bool:
        """Skip saved logins that would fail or install another account's tokens."""
        if not self._has_credentials(account):
            return False
        if account.provider != "claude":
            return True
        state = self._usage_state_cache.get(account_key(account))
        if state and state.display in (claude_rows.CLOBBERED_LABEL, claude_rows.LOGIN_REQUIRED_LABEL):
            return False
        return saved_login_belongs_to_account(account)

    def _on_claude_account_click(self, sender):
        self._switch_account("claude", sender._email)

    def _on_codex_account_click(self, sender):
        self._switch_account("codex", sender._email)

    def _switch_account(self, provider: str, email: str):
        active = get_active_account(self.config_path, provider=provider)
        if active and active.email == email:
            return
        if provider in self._switch_in_progress:
            rumps.notification(
                title=APP_NAME,
                subtitle=f"{PROVIDER_LABELS[provider]} switch already running",
                message="Wait for the current switch to finish.",
            )
            return

        self._switch_in_progress.add(provider)

        def _switch():
            error = None
            try:
                if provider == "claude":
                    switch_account(email, self.config_path)
                else:
                    switch_codex_account(email, self.config_path)
            except Exception as exc:
                error = str(exc)

            def _finish():
                self._switch_in_progress.discard(provider)
                if error:
                    rumps.alert(title="Error", message=error)
                else:
                    rumps.notification(
                        title=APP_NAME,
                        subtitle=f"{PROVIDER_LABELS[provider]} account switched",
                        message=email,
                    )
                self._rebuild_menu()
                self._claude_poller.poll_now()
                self._fetch_all_usage()

            _on_main_thread(_finish)

        threading.Thread(target=_switch, daemon=True).start()

    def _on_add_claude_account(self, _):
        """Add a new Claude Code account via claude auth login."""
        if not check_claude_cli():
            rumps.alert(
                title="Claude CLI not found",
                message="Please install Claude Code before adding an account.",
            )
            return

        def _add():
            try:
                result = add_new_account(self.config_path)
                if result:
                    title, subtitle, message = (
                        APP_NAME,
                        "Claude account added",
                        f"{result.email} ({result.subscription_type})",
                    )
                else:
                    title, subtitle, message = (
                        APP_NAME,
                        "Cancelled",
                        "Login was cancelled or failed.",
                    )
            except Exception as exc:
                title, subtitle, message = APP_NAME, "Error", str(exc)

            def _finish():
                rumps.notification(title=title, subtitle=subtitle, message=message)
                self._rebuild_menu()
                self._fetch_all_usage()

            _on_main_thread(_finish)

        threading.Thread(target=_add, daemon=True).start()

    def _on_add_codex_account(self, _):
        """Add a new Codex CLI account via codex login."""
        if not check_codex_cli():
            rumps.alert(
                title="Codex CLI not found",
                message="Please install Codex CLI before adding an account.",
            )
            return

        def _add():
            try:
                result = add_new_codex_account(self.config_path)
                if result:
                    title, subtitle, message = (
                        APP_NAME,
                        "Codex account added",
                        f"{result.email} ({result.subscription_type})",
                    )
                else:
                    title, subtitle, message = (
                        APP_NAME,
                        "Cancelled",
                        "Login was cancelled or failed.",
                    )
            except Exception as exc:
                title, subtitle, message = APP_NAME, "Error", str(exc)

            def _finish():
                rumps.notification(title=title, subtitle=subtitle, message=message)
                self._rebuild_menu()
                self._fetch_all_usage()

            _on_main_thread(_finish)

        threading.Thread(target=_add, daemon=True).start()

    def _on_toggle_auto_switch(self, sender):
        provider = sender._provider
        settings = load_settings(self.config_path)
        enabled = not settings.auto_switch.get(provider, False)
        set_auto_switch_enabled(provider, enabled, self.config_path)
        self._rebuild_menu()
        rumps.notification(
            title=APP_NAME,
            subtitle=f"Auto-switch {PROVIDER_LABELS[provider]}",
            message="Enabled" if enabled else "Disabled",
        )

    def _on_toggle_auto_start_window(self, sender):
        enabled = not load_settings(self.config_path).auto_start_window
        set_auto_start_window(enabled, self.config_path)
        sender.state = 1 if enabled else 0

    def _fetch_all_usage(self):
        """Fetch usage for all accounts in a background thread."""
        if self._refresh_in_progress:
            return
        self._refresh_in_progress = True
        before = get_active_account(self.config_path, provider="claude")

        def _fetch():
            auto_switch_results = []
            active_changed = False
            try:
                # The live login can change outside the app (/login in Claude Code), so
                # all_rows works out who is live from the Keychain before reading usage.
                settings = load_settings(self.config_path)
                claude_live, claude_states = self._claude_poller.all_rows(
                    self.config_path, settings.auto_start_window, self._may_send_hello
                )
                after = get_active_account(self.config_path, provider="claude")
                active_changed = (before and before.email) != (after and after.email)
                self._title_state = claude_states.get(claude_live.email) if claude_live else None
                codex_active = get_active_account(self.config_path, provider="codex")

                for account in load_accounts(self.config_path):
                    if account.provider == "claude":
                        state = claude_states.get(account.email)
                        if state is None:
                            continue
                    else:
                        state = self._fetch_usage_state(account, codex_active)
                    key = account_key(account)
                    self._usage_state_cache[key] = state
                    self._usage_cache[key] = state.display

                for provider in ("claude", "codex"):
                    result = self._attempt_auto_switch(provider)
                    if result:
                        auto_switch_results.append(result)
            finally:
                def _finish():
                    self._refresh_in_progress = False
                    if active_changed or any(result["status"] == "switched" for result in auto_switch_results):
                        self._rebuild_menu()
                    self._update_title()
                    self._update_usage_labels()
                    for result in auto_switch_results:
                        self._notify_auto_switch_result(result)
                    if any(result["status"] == "switched" for result in auto_switch_results):
                        self._fetch_all_usage()

                _on_main_thread(_finish)

        threading.Thread(target=_fetch, daemon=True).start()

    def _may_send_hello(self, email: str) -> bool:
        now = time.time()
        if now - self._last_hello.get(email, 0) < warmup.COOLDOWN_SECONDS:
            return False
        self._last_hello[email] = now
        return True

    def _update_title(self):
        """Show the live Claude account's 5-hour usage next to the menu bar icon."""
        state = getattr(self, "_title_state", None)
        window = next((w for w in state.windows if w.label == "5h"), None) if state else None
        self.title = f"{window.percent:.0f}%" if window else ""

    def _fetch_usage_state(self, account, active_account) -> UsageState:
        try:
            if account.provider == "codex":
                usage = (
                    fetch_active_codex_usage()
                    if active_account and active_account.email == account.email
                    else fetch_codex_usage_for_account(account.email)
                )
                return codex_usage_state(usage)
        except Exception:
            pass
        return UsageState(available=False, display="Usage unavailable")

    def _attempt_auto_switch(self, provider: str) -> dict | None:
        settings = load_settings(self.config_path)
        active = get_active_account(self.config_path, provider=provider)
        if not active:
            return None

        active_state = self._usage_state_cache.get(account_key(active))
        if not active_state or not should_auto_switch(
            active_state,
            settings.auto_switch.get(provider, False),
            settings.auto_switch_threshold,
        ):
            return None

        now = time.time()
        last_attempt = self._last_auto_switch_attempt.get(provider, 0)
        if now - last_attempt < AUTO_SWITCH_COOLDOWN_SECONDS:
            return None
        self._last_auto_switch_attempt[provider] = now

        accounts = load_accounts(self.config_path)
        target = choose_auto_switch_target(
            provider=provider,
            accounts=accounts,
            active_email=active.email,
            usage_by_account=self._usage_state_cache,
            has_credentials=self._can_auto_switch_to,
            threshold=settings.auto_switch_threshold,
        )
        if not target:
            return {"status": "no_target", "provider": provider, "email": active.email}

        try:
            if provider == "claude":
                switch_account(target.email, self.config_path)
            else:
                switch_codex_account(target.email, self.config_path)
        except Exception as exc:
            return {
                "status": "error",
                "provider": provider,
                "email": active.email,
                "message": str(exc),
            }

        return {"status": "switched", "provider": provider, "email": target.email}

    def _notify_auto_switch_result(self, result: dict):
        provider = result["provider"]
        label = PROVIDER_LABELS[provider]
        if result["status"] == "switched":
            rumps.notification(
                title=APP_NAME,
                subtitle=f"Auto-switched {label}",
                message=result["email"],
            )
        elif result["status"] == "no_target":
            rumps.notification(
                title=APP_NAME,
                subtitle=f"{label} limit reached",
                message="No available account to switch to.",
            )
        elif result["status"] == "error":
            rumps.notification(
                title=APP_NAME,
                subtitle=f"{label} auto-switch failed",
                message=result.get("message", "Unknown error"),
            )

    def _update_usage_labels(self):
        """Update usage labels in the menu from cache."""
        for key, item in self._usage_items.items():
            usage_text = self._usage_cache.get(key, "Usage unavailable")
            item.title = f"       \u2502  {usage_text}"

    def _on_refresh_usage(self, _):
        """Refresh usage data for all accounts."""
        self._claude_poller.poll_now()
        self._fetch_all_usage()

    def _on_periodic_usage_refresh(self, _):
        self._fetch_all_usage()

    def _on_remove_account(self, sender):
        """Remove a saved account."""
        email = sender._email
        provider = sender._provider
        active = get_active_account(self.config_path, provider=provider)

        if active and active.email == email:
            rumps.alert(
                title="Cannot remove",
                message=f"You cannot remove the active {PROVIDER_LABELS[provider]} account. Switch first.",
            )
            return

        if provider == "claude":
            remove_saved_account(email, self.config_path)
        else:
            remove_codex_account(email, self.config_path)
        rumps.notification(
            title=APP_NAME,
            subtitle=f"{PROVIDER_LABELS[provider]} account removed",
            message=email,
        )
        self._rebuild_menu()
        self._fetch_all_usage()


def main():
    ClaudeSwitcherApp().run()


if __name__ == "__main__":
    main()
